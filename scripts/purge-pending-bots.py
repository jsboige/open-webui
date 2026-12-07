"""Purge the automated signups sitting in `pending` on the seven OWUI tenants.

The fleet receives bot signups almost every day (measured since 2026-09-28: 5 to
15 accounts per wave, on 1 to 6 tenants at once). They cannot log in while
`role = pending`, so they are harmless, but they pollute the admin list and hide
the rare real student who is waiting for approval.

Modes
  plan   (default) READ-ONLY: list every pending account of the seven tenants,
         classify it, write the export + its fingerprint, print a summary.
  apply  delete ONLY the accounts that are (1) named in the export, (2) still
         `pending` at deletion time and (3) classed `bot`. Anything not clearly a
         bot is kept and listed for review. Needs `--yes`.

Usage
  python scripts/purge-pending-bots.py plan  [--out DIR]
  python scripts/purge-pending-bots.py apply --yes

Safety
  - `plan` never modifies anything: every question is answered from the export.
  - `apply` refuses to run without an export, re-reads the live roles before any
    deletion, and never touches an account that is not classed `bot`.
  - Run a fresh full backup first: python scripts/backup-owui-tenants.py
  - Never prints credentials, tokens or password hashes. The export holds the
    public fields returned by GET /api/v1/users (no password).
"""

import datetime as dt
import hashlib
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CTX = ssl.create_default_context()
PER_PAGE = 30
TENANTS = ('EPF', 'EPF_GENAI', 'ESG', 'ECE', 'EPITA', 'PAUWELS', 'MYIA')

# Domains carried only by automated signups in this fleet (measured since 2026-09-28).
BOT_DOMAINS = {
    'example.com',
    'example.org',
    'example.net',
    'probe.local',
    'owui-probe.net',
    'qq.com',
    'x.com',
    'laoyefz.com',
    'mailinator.com',
    'proton.me',
    '1tmj4d.com',
    '2bc5qs.com',
    '09us7u.com',
    'jo68quip.com',
    'qpo5ju86.com',
    'yy3b00bx.com',
    'b7brug.com',
    'tmr53g.com',
    'mail.123nhh.xyz',
    '123nhh.xyz',
    'zmail.test',
    'tjke.loc',
    'arng.loc',
    'wcgi.loc',
    'ybie.loc',
}
BOT_DOMAIN_SUFFIXES = ('.test', '.loc', '.invalid', '.local')
BOT_NAMES = {
    'probe',
    'probes',
    'tmp tmp',
    'i124622 probe',
    'ops probe',
    'owui-odnq',
    'owui-sbq9',
    'admin',
    'zz',
    'a',
    'p',
    'retest',
    'pentest',
    'sysaudit',
    'ow',
    'p2s',
    'sec',
    'research',
    'ops',
    'prl',
    'x',
    'upmcl1z',
    'tmp',
}
# Read by eye on 2026-12-07, all automated signups already logged in the registry
# ('Harvest' wave of 2026-10-17, random name == local-part) or a manual test
# signup ('SecurityTest', same gmail on four tenants the same day): none is a student.
BOT_EMAILS = {
    'hvhefceeyh@gmail.com',
    'unjxjciv@gmail.com',
    'adminadmin@gmail.com',
}
HUMAN_LOCAL = re.compile(r'^[a-z]+[._-][a-z]+$')  # first.last, first_last
WORD_LOCAL = re.compile(r'^[a-z]{4,}$')  # one plain word


def attr(name, default=None):
    """Read --name VALUE from argv (and drop it, so mode detection stays simple)."""
    if name in sys.argv:
        i = sys.argv.index(name)
        try:
            value = sys.argv[i + 1]
        except IndexError:
            raise SystemExit(f'{name} needs a value')
        del sys.argv[i : i + 2]
        return value
    return default


OUT_DIR = Path(
    attr('--out') or ROOT / 'backups' / 'preservation' / ('pending-purge-' + dt.datetime.now(dt.UTC).strftime('%Y%m%d'))
)
EXPORT = OUT_DIR / 'pending_export.json'


def load_env():
    """Read the tenant credentials. `.env` is a dotfile: the "*.env" glob misses it."""
    env = {}
    for p in [ROOT / '.env'] + sorted(ROOT.glob('*.env')):
        if not p.exists():
            continue
        for raw in p.read_text(encoding='utf-8', errors='replace').splitlines():
            line = raw.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            env.setdefault(k.strip(), v.strip().strip("'").strip('"'))
    return env


ENV = load_env()


def call(url, data=None, headers=None, method=None, timeout=90):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    if body:
        req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')
    except Exception as e:  # noqa: BLE001
        return None, f'{type(e).__name__}: {e}'


def signin(tenant):
    base = ENV[f'{tenant}_URL'].rstrip('/')
    st, body = call(
        f'{base}/api/v1/auths/signin',
        {'email': ENV.get(f'{tenant}_EMAIL'), 'password': ENV.get(f'{tenant}_PASSWORD')},
        method='POST',
    )
    if st != 200:
        print(f'[{tenant}] signin FAIL {st} :: {body[:90]}')
        return base, None
    return base, {'Authorization': 'Bearer ' + json.loads(body)['token']}


def list_users(base, H):
    """Full pagination: stop on an EMPTY page (the server caps per_page at 30)."""
    users, page = [], 1
    while page <= 80:
        st, body = call(f'{base}/api/v1/users/?page={page}&per_page={PER_PAGE}', headers=H)
        if st != 200:
            print(f'  users page{page} FAIL {st} :: {body[:80]}')
            return None
        batch = json.loads(body)
        batch = batch.get('users') if isinstance(batch, dict) else batch
        if not batch:
            return users
        users.extend(batch)
        page += 1
    return None


def classify(u):
    email = (u.get('email') or '').lower()
    local, _, domain = email.partition('@')
    name = (u.get('name') or '').strip()
    lname = name.lower().strip('. ')
    if domain in BOT_DOMAINS or domain.endswith(BOT_DOMAIN_SUFFIXES):
        return 'bot', 'domain'
    if email in BOT_EMAILS:
        return 'bot', 'listed-bot-or-test'
    if lname in BOT_NAMES:
        return 'bot', 'name'
    # A name that is a bare random token (mixed digits, or 2-3 consonant letters).
    if name and (re.fullmatch(r'[a-z0-9]{5,10}', lname) and re.search(r'\d', lname)):
        return 'bot', 'random-name'
    # Local-part: a human writes words; a script writes alnum soup.
    if not HUMAN_LOCAL.match(local) and not WORD_LOCAL.match(local):
        if re.search(r'\d', local) or len(local) >= 10 or len(local) <= 3:
            return 'bot', 'random-local'
    if name and not re.search(r'[aeiouyàâéèêîôû]', lname) and len(lname) <= 5:
        return 'bot', 'random-name'
    return 'uncertain', 'not-clearly-a-bot'


def when(ts):
    try:
        return dt.datetime.fromtimestamp(int(ts or 0), dt.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
    except Exception:  # noqa: BLE001
        return '?'


def sha256_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def plan():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    export = {
        'generated_at': dt.datetime.now(dt.UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'rule': 'delete only accounts classed bot, still pending at apply time, named in this export',
        'tenants': {},
    }
    tot = {'bot': 0, 'uncertain': 0}
    for tenant in TENANTS:
        base, H = signin(tenant)
        if not H:
            continue
        users = list_users(base, H)
        if users is None:
            print(f'[{tenant}] INCOMPLETE listing -> tenant skipped, nothing exported as deletable')
            export['tenants'][tenant] = {'complete': False, 'pending': []}
            continue
        pend = [u for u in users if u.get('role') == 'pending']
        rows = []
        for u in pend:
            verdict, reason = classify(u)
            rows.append(
                {
                    'id': u.get('id'),
                    'name': u.get('name'),
                    'email': u.get('email'),
                    'created_at': when(u.get('created_at')),
                    'verdict': verdict,
                    'reason': reason,
                    'record': u,
                    'force_keep': False,
                }
            )
            tot[verdict] += 1
        export['tenants'][tenant] = {'complete': True, 'total_users': len(users), 'pending': rows}
        print(
            f'[{tenant:9s}] total={len(users)} pending={len(pend)} '
            f'bot={sum(r["verdict"] == "bot" for r in rows)} '
            f'uncertain={sum(r["verdict"] == "uncertain" for r in rows)}'
        )
    EXPORT.write_text(json.dumps(export, ensure_ascii=False, indent=1), encoding='utf-8')
    (OUT_DIR / 'README.txt').write_text(
        "Export des comptes 'pending' des 7 tenants Open WebUI avant purge.\n"
        f'Genere le {export["generated_at"]} par scripts/purge-pending-bots.py plan.\n'
        f'sha256(pending_export.json) = {sha256_file(EXPORT)}\n'
        f'total: bot={tot["bot"]} uncertain={tot["uncertain"]}\n'
        "Chaque entree porte l'enregistrement public renvoye par GET /api/v1/users (pas de mot de passe).\n"
        "Restaurer un compte = le recreer par signup (le mot de passe n'est pas conserve ici).\n",
        encoding='utf-8',
    )
    print(f'\nexport: {EXPORT} ({EXPORT.stat().st_size} bytes) sha256={sha256_file(EXPORT)[:16]}')
    print(f'TOTAL pending: bot={tot["bot"]} uncertain={tot["uncertain"]}')
    print('\n=== comptes NON classes bot (conserves par apply) ===')
    for tenant, t in export['tenants'].items():
        for r in t['pending']:
            if r['verdict'] != 'bot':
                print(f'  [{tenant:9s}] {r["created_at"]} name={r["name"]!r} email={r["email"]}')
    return 0


def apply():
    if '--yes' not in sys.argv:
        print('refusing: apply needs --yes (run plan, read the export, then re-run)')
        return 2
    if not EXPORT.exists():
        print(f'no export at {EXPORT}: run plan first (or pass --out)')
        return 2
    export = json.loads(EXPORT.read_text(encoding='utf-8'))
    deleted = failed = kept = 0
    for tenant in TENANTS:
        t = export['tenants'].get(tenant)
        if not t or not t.get('complete'):
            print(f'[{tenant}] not in export or incomplete -> SKIPPED')
            continue
        targets = {r['id'] for r in t['pending'] if r['verdict'] == 'bot' and not r['force_keep']}
        base, H = signin(tenant)
        if not H:
            continue
        users = list_users(base, H)
        if users is None:
            print(f'[{tenant}] INCOMPLETE listing at apply time -> SKIPPED, nothing deleted')
            continue
        now_pending = {u['id']: u for u in users if u.get('role') == 'pending'}
        todo = [i for i in targets if i in now_pending]
        ok = fail = 0
        for i in todo:
            st, body = call(f'{base}/api/v1/users/{i}', headers=H, method='DELETE', timeout=60)
            if st == 200:
                ok += 1
            else:
                fail += 1
                print(f'  [{tenant}] DELETE {i} -> {st} {body[:80]}')
            time.sleep(0.05)
        deleted, failed = deleted + ok, failed + fail
        left = list_users(base, H)
        n_left = sum(1 for u in (left or []) if u.get('role') == 'pending')
        kept += n_left
        print(f'[{tenant:9s}] targets={len(targets)} deleted={ok} failed={fail} pending_left={n_left}')
    print(f'\nTOTAL deleted={deleted} failed={failed} pending_left={kept}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(apply() if 'apply' in sys.argv else plan())
