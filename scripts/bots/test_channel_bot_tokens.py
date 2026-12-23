"""Offline tests for the channel bot's access-token renewal (no server, no credentials).

Run inside the bot image, where its runtime dependencies are installed:
  python scripts/bots/test_channel_bot_tokens.py
or with the bot's Dockerfile as the build target and its image as the test runner.
"""
import asyncio
import base64
import json
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, PropertyMock

import aiohttp

try:
    import channel_bot as bot
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import channel_bot as bot


FAILURES = []


def check(name, ok, detail=''):
    print(f"{'OK  ' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        FAILURES.append(name)


def make_token(lifetime_seconds):
    claims = {'id': 'u', 'sid': 's', 'typ': 'session', 'exp': int(time.time()) + lifetime_seconds}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')
    return f'header.{payload}.sig'


def make_sio(connected=True):
    """socket.io mock whose `connected` reads like the real client's own state."""
    state = {'connected': connected}
    sio = MagicMock()

    async def connect(*args, **kwargs):
        state['connected'] = True

    async def disconnect(*args, **kwargs):
        state['connected'] = False

    sio.connect = AsyncMock(side_effect=connect)
    sio.disconnect = AsyncMock(side_effect=disconnect)
    type(sio).connected = PropertyMock(side_effect=lambda: state['connected'])
    return sio, state


def fast_sleep():
    count = {'n': 0}
    real_sleep = asyncio.sleep

    async def sleep(delay):
        count['n'] += 1
        if count['n'] > 30:
            raise AssertionError('retry/keep-alive loop never left')
        await real_sleep(0)

    return count, sleep


async def main():
    # 1. Read JWT expiry locally; an opaque token must not be treated as permanent.
    client = bot.OWUIClient('http://unused')
    check('empty token is expired', client.token_remaining() == 0.0)
    client.token = make_token(900)
    remaining = client.token_remaining()
    check('token_remaining reads JWT exp', 880 < remaining <= 900, f'{remaining:.0f}s')
    client.token = 'opaque-not-a-jwt'
    check('opaque token renews after TOKEN_UNKNOWN_TTL', client.token_remaining() <= bot.TOKEN_UNKNOWN_TTL)

    # 2. A fresh token is not renewed needlessly.
    client.token = make_token(900)
    client.login = AsyncMock(return_value=True)
    check('no needless login on a fresh token', await bot.ChannelBot(client)._ensure_logged_in())
    check('login not called on a fresh token', client.login.await_count == 0)

    # 3. The join loop signs in again before the token dies.
    fresh_client = bot.OWUIClient('http://unused')
    fresh_client.token = make_token(60)  # inside TOKEN_REFRESH_MARGIN
    cb = bot.ChannelBot(fresh_client)

    async def fake_login(email, password):
        fresh_client.token = make_token(900)
        fresh_client.token_time = time.time()
        return True

    fresh_client.login = AsyncMock(side_effect=fake_login)
    cb.sio, sio_state = make_sio()
    cb.sio.call = AsyncMock(return_value={'id': 'u', 'name': 'test'})
    joined = await cb._connect_and_join()
    check('authenticated join accepted', joined)
    check('token after join is the fresh one (900 s)', fresh_client.token_remaining() > 800)
    check('join uses the fresh token', cb.sio.call.await_args.args[1]['auth']['token'] == fresh_client.token)

    count, sleep = fast_sleep()
    original_sleep = asyncio.sleep
    asyncio.sleep = sleep
    cb._running = True
    fresh_client.token = make_token(60)  # put the token inside the refresh margin again
    try:
        await cb._keep_connected()
    finally:
        asyncio.sleep = original_sleep
        cb._running = False
    check('keep-alive disconnects before the token expires', cb.sio.disconnect.await_count >= 1)

    # A server-side drop also leaves the loop (without our own disconnect).
    fresh_client.token = make_token(900)
    cb.sio.disconnect.reset_mock()
    sio_state['connected'] = False
    count, sleep = fast_sleep()
    asyncio.sleep = sleep
    cb._running = True
    try:
        await cb._keep_connected()
    finally:
        asyncio.sleep = original_sleep
        cb._running = False
    check('server-side drop leaves the keep-alive loop', count['n'] <= 1)
    check('no self-disconnect on a server-side drop with a fresh token', cb.sio.disconnect.await_count == 0)

    # 4. A None answer is a failure, recovered by a fresh login inside the same call.
    bad_client = bot.OWUIClient('http://unused')
    initial_token = make_token(900)
    bad_client.token = initial_token
    cb2 = bot.ChannelBot(bad_client)

    async def fake_bad_login(email, password):
        bad_client.token = make_token(1800)
        bad_client.token_time = time.time()
        return True

    bad_client.login = AsyncMock(side_effect=fake_bad_login)
    cb2.sio, sio_state2 = make_sio()
    cb2.sio.call = AsyncMock(side_effect=[None, {'id': 'u', 'name': 'test'}])
    cb2._running = False
    joined2 = await cb2._connect_and_join()
    check('None join triggers a fresh login', bad_client.login.await_count == 1, str(bad_client.login.await_count))
    check('None join recovered within the same call', joined2)
    check('second connect uses the fresh token', cb2.sio.connect.await_count == 2)
    second_auth = cb2.sio.connect.await_args_list[1].kwargs['auth']['token']
    check(
        'retry carries the renewed token, not the refused one',
        second_auth == bad_client.token and second_auth != initial_token,
    )
    check(
        'renewed token has a later expiry',
        bad_client.token_remaining() > 1700,
        f'{bad_client.token_remaining():.0f}s',
    )

    # 5. If the fresh login fails too, the round fails; anonymous is never success.
    cb2.sio.call = AsyncMock(return_value=None)
    bad_client.login = AsyncMock(return_value=False)
    joined3 = await cb2._connect_and_join()
    check('refused join is reported as failure', joined3 is False)
    check('refused join disconnects the anonymous socket', not cb2.sio.connected)

    # 6. A restart during an OWUI outage retries the initial login rather than exiting.
    boot_client = bot.OWUIClient('http://unused')
    boot_token = make_token(900)
    boot_client.login = AsyncMock(side_effect=[False, False, True])
    boot_client.get_channels = AsyncMock(return_value=[])

    boot_attempts = {'n': 0}

    async def boot_login(email, password):
        boot_attempts['n'] += 1
        if boot_attempts['n'] < 3:
            return False
        boot_client.token = boot_token
        boot_client.token_time = time.time()
        return True

    boot_client.login.side_effect = boot_login
    boot_cb = bot.ChannelBot(boot_client)
    boot_cb._connect_and_join = AsyncMock(return_value=True)
    boot_cb._keep_connected = AsyncMock(side_effect=lambda: setattr(boot_cb, '_running', False))
    bot.BOT_CHANNELS = 'one channel'
    count, sleep = fast_sleep()
    asyncio.sleep = sleep
    try:
        await boot_cb.start()
    finally:
        asyncio.sleep = original_sleep
        bot.BOT_CHANNELS = ''
    check('initial sign-in failures are retried', boot_client.login.await_count == 3)
    check('bot eventually joins after the boot race', boot_cb._connect_and_join.await_count == 1)
    check('bounded boot-race test used two retries', count['n'] == 2)

    # 7. Stopping while the initial login is refused still terminates cleanly.
    stop_client = bot.OWUIClient('http://unused')
    stop_client.login = AsyncMock(return_value=False)
    stop_cb = bot.ChannelBot(stop_client)

    async def stop_after_retry(delay):
        stop_cb._running = False

    asyncio.sleep = stop_after_retry
    try:
        await stop_cb.start()
    finally:
        asyncio.sleep = original_sleep
    check('stop interrupts the initial-login retry loop', stop_client.login.await_count == 1)

    # 8. A transport error or a malformed answer during sign-in is a failed login.
    net_client = bot.OWUIClient('http://unused')
    net_client.session = MagicMock()
    net_client.session.closed = False
    net_client.session.post = MagicMock(side_effect=aiohttp.ClientConnectionError('refused'))
    check('transport error during login returns False', await net_client.login('u', 'p') is False)
    net_client.session.post = MagicMock(side_effect=OSError('refused'))
    check('OS error during login returns False', await net_client.login('u', 'p') is False)
    net_client.session.post = MagicMock(side_effect=ValueError('not json'))
    check('malformed answer during login returns False', await net_client.login('u', 'p') is False)


asyncio.run(main())
print(f'\n{len(FAILURES)} failure(s)')
sys.exit(1 if FAILURES else 0)
