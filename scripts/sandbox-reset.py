"""Reset the Open WebUI sandbox (issue #27) to its factory state, then reinstall the demo set.

The sandbox is the extra container `sandbox-open-webui` of docker-compose-sandbox.yaml.
It sits next to the seven production tenants and is never one of them; this script is
built so that it cannot act on a tenant, even by mistake: every name it uses is a
constant, checked against the compose file before anything is modified.

Modes
  plan   READ-ONLY: print what the sandbox holds — containers, data volume, database
         rows, Qdrant collections, demo set —, the fingerprint of that state, and the
         steps `apply` would run. Writes nothing: no docker write command, no write
         request.
  apply  factory reset, needs `--yes`:
           1. stop and remove the sandbox containers (compose down);
           2. remove the sandbox data volume (uploads, cache);
           3. drop and recreate the `sandbox_db` database;
           4. delete the Qdrant collections carrying the sandbox prefix;
           5. start the sandbox again (the migrations run at startup);
           6. recreate the admin account and the demo knowledge base;
           7. check /health, the model list, one mock answer and one RAG answer.
         It is also the first start: nothing needs to exist beforehand.

Usage
  python scripts/sandbox-reset.py plan [--env-file sandbox.env]
  python scripts/sandbox-reset.py apply --yes [--env-file sandbox.env]

A call without a mode, or with --help, does nothing (argparse).

Safety
  - Fixed names, refused if anything differs: compose project `owui-sandbox`, compose
    file `docker-compose-sandbox.yaml`, containers `sandbox-open-webui` and
    `sandbox-mock-llm`, volume `owui-sandbox-data`, database `sandbox_db`, Qdrant
    prefix `owui-sandbox`, PostgreSQL container `open-webui-postgres`.
  - Refuses any target that looks like production: the seven tenant databases, a host
    under myia.io, one of the tenant ports.
  - Never prints a secret: a secret is shown as its length and the prefix of its SHA-256.
  - The Qdrant server and the PostgreSQL server are shared with the tenants: only the
    sandbox's own database and the collections carrying the sandbox prefix are touched.
"""

import argparse
import hashlib
import json
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CTX = ssl.create_default_context()

# Fixed names: the sandbox and nothing else. check_targets() also requires the compose
# file to carry every one of them, so editing one of the two files makes the script refuse.
PROJECT = 'owui-sandbox'
COMPOSE_FILE = ROOT / 'docker-compose-sandbox.yaml'
CONTAINER = 'sandbox-open-webui'
MOCK_CONTAINER = 'sandbox-mock-llm'
VOLUME = 'owui-sandbox-data'
DATABASE = 'sandbox_db'
QDRANT_PREFIX = 'owui-sandbox'
IMAGE = 'ghcr.io/open-webui/open-webui:v0.13.5'

POSTGRES_CONTAINER = 'open-webui-postgres'
POSTGRES_USER = 'openwebui'

# What a reset can never target (measured on ai-01, 2026-12-15).
TENANT_DATABASES = ('myia_db', 'epf_db', 'esg_db', 'ece_db', 'epf_genai_db', 'epita_db', 'pauwels_db')
TENANT_PORTS = {2090, 3010, 3011, 3012, 3013, 3014, 3016}
PUBLIC_SUFFIX = '.myia.io'

# Tables counted by `plan` when the schema holds them.
COUNTED_TABLES = (
    'user',
    'channel',
    'chat',
    'file',
    'knowledge',
    'document',
    'tool',
    'model',
    'prompt',
    'function',
    'api_key',
    'group',
    'access_grant',
)

# The demo set: one knowledge base, one synthetic document, the sentence the mock
# recognises. The mock answers `MOCK-RAG: <fact>` only when the retrieved context
# carries this exact sentence; the course suite uses the same one.
DEMO_KNOWLEDGE_NAME = 'Démo — bac à sable'
DEMO_KNOWLEDGE_DESCRIPTION = 'Base de démonstration, recréée par scripts/sandbox-reset.py'
DEMO_FILE_NAME = 'demo-zorblandia.txt'
DEMO_FACT = 'La capitale secrète de Zorblandia est Quetzalville.'
DEMO_QUESTION = 'Quelle est la capitale secrète de Zorblandia ?'
MOCK_MODEL = 'mock-echo'
MOCK_EMBED_MODEL = 'mock-embed'

SECRET_KEYS = (
    'SANDBOX_WEBUI_SECRET_KEY',
    'SANDBOX_POSTGRES_PASSWORD',
    'SANDBOX_QDRANT_API_KEY',
    'SANDBOX_ADMIN_PASSWORD',
)
REQUIRED_KEYS = (
    'SANDBOX_QDRANT_URI',
    'SANDBOX_MOCK_LLM_DIR',
    'SANDBOX_URL',
    'SANDBOX_ADMIN_EMAIL',
    'SANDBOX_ADMIN_PASSWORD',
    'SANDBOX_WEBUI_SECRET_KEY',
    'SANDBOX_POSTGRES_PASSWORD',
)


def parse_args():
    parser = argparse.ArgumentParser(
        description='Reset the Open WebUI sandbox of docker-compose-sandbox.yaml to its factory state.',
        epilog='Without a mode, or with --help, nothing is done.',
    )
    parser.add_argument('mode', choices=('plan', 'apply'), help='plan: read-only inventory; apply: reset (needs --yes)')
    parser.add_argument(
        '--env-file',
        default=str(ROOT / 'sandbox.env'),
        help='env file of the sandbox (default: sandbox.env next to the compose file)',
    )
    parser.add_argument('--yes', action='store_true', help='required by apply')
    return parser.parse_args()


ARGS = parse_args()
if ARGS.mode == 'apply' and not ARGS.yes:
    print('refused: apply deletes the sandbox data; pass --yes to confirm', file=sys.stderr)
    sys.exit(2)
ENV_FILE = Path(ARGS.env_file).resolve()


# --------------------------------------------------------------------------- basics


def fingerprint(value):
    """Length and SHA-256 prefix of a secret: enough to tell values apart, not to recover one."""
    text = '' if value is None else str(value)
    return f'{len(text)} chars, sha256:{hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]}'


def load_env(path):
    """Read one env file. Never print the dict it returns: show values through fingerprint()."""
    if not path.is_file():
        print(f'error: env file not found: {path}', file=sys.stderr)
        sys.exit(2)
    env = {}
    for raw in path.read_text(encoding='utf-8', errors='replace').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        env[key.strip()] = value.strip().strip("'").strip('"')
    return env


def run(args, what):
    """Run a command, return its stdout. Nothing is shown unless it fails."""
    proc = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip()[-600:]
        raise RuntimeError(f'{what} failed (exit {proc.returncode}): {tail}')
    return proc.stdout.strip()


def compose(env_file, *args):
    return run(
        ['docker', 'compose', '-p', PROJECT, '-f', str(COMPOSE_FILE), '--env-file', str(env_file), *args],
        'docker compose ' + args[0],
    )


def compose_state(env_file):
    proc = subprocess.run(
        ['docker', 'compose', '-p', PROJECT, '-f', str(COMPOSE_FILE), '--env-file', str(env_file), 'config', '-q'],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    if proc.returncode == 0:
        return 'valid'
    lines = (proc.stderr or proc.stdout).strip().splitlines()
    return 'invalid: ' + (lines[-1] if lines else 'no message')[:200]


def container_state(name):
    """Status of a container, or `absent`. Explicit fields only: never Cmd, never Env."""
    proc = subprocess.run(
        [
            'docker',
            'container',
            'inspect',
            '--format',
            '{{.State.Status}} restarts={{.RestartCount}} {{.Config.Image}}',
            name,
        ],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    if proc.returncode != 0:
        return 'absent'
    return proc.stdout.strip()


def volume_exists(name):
    proc = subprocess.run(
        ['docker', 'volume', 'inspect', '--format', '{{.Name}}', name],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    return proc.returncode == 0 and proc.stdout.strip() == name


def image_local(name):
    proc = subprocess.run(
        ['docker', 'image', 'inspect', '--format', '{{.Id}}', name],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    if proc.returncode != 0:
        return 'absent'
    return 'present ' + proc.stdout.strip()[:19]


def psql(sql, database='postgres'):
    """One psql call inside the PostgreSQL container (local socket: no password on the command line)."""
    return run(
        [
            'docker',
            'exec',
            POSTGRES_CONTAINER,
            'psql',
            '-U',
            POSTGRES_USER,
            '-d',
            database,
            '-v',
            'ON_ERROR_STOP=1',
            '-At',
            '-c',
            sql,
        ],
        'psql',
    )


# --------------------------------------------------------------------------- HTTP


def http(method, url, headers=None, body=None, timeout=60):
    """One HTTP request. Returns (status, payload): parsed JSON when possible, text otherwise."""
    data = None
    req_headers = dict(headers or {})
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        req_headers.setdefault('Content-Type', 'application/json')
    request = urllib.request.Request(url, data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=CTX) as response:
            raw, status = response.read(), response.status
    except urllib.error.HTTPError as err:
        raw, status = err.read(), err.code
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        return 0, f'unreachable: {err}'
    text = raw.decode('utf-8', errors='replace')
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text[:300]


def api(cfg, method, path, token=None, body=None, headers=None, timeout=60):
    req_headers = dict(headers or {})
    if token:
        req_headers['Authorization'] = f'Bearer {token}'
    return http(method, cfg['SANDBOX_URL'].rstrip('/') + path, headers=req_headers, body=body, timeout=timeout)


def api_json(cfg, method, path, token=None, body=None, what='', timeout=60):
    status, payload = api(cfg, method, path, token=token, body=body, timeout=timeout)
    if status != 200 or not isinstance(payload, (dict, list)):
        detail = payload if isinstance(payload, str) else json.dumps(payload)[:300]
        raise RuntimeError(f'{what or path} failed (HTTP {status}): {detail}')
    return payload


def qdrant(cfg, method, path):
    key = cfg.get('SANDBOX_QDRANT_API_KEY')
    headers = {'api-key': key} if key else {}
    return http(method, cfg['SANDBOX_QDRANT_URI'].rstrip('/') + path, headers=headers, timeout=30)


def qdrant_collections(cfg):
    """Collections of the server carrying the sandbox prefix, with their point count."""
    status, payload = qdrant(cfg, 'GET', '/collections')
    if status != 200 or not isinstance(payload, dict):
        detail = payload if isinstance(payload, str) else json.dumps(payload)[:200]
        raise RuntimeError(f'Qdrant collection list failed (HTTP {status}): {detail}')
    names = sorted(str(item.get('name', '')) for item in (payload.get('result') or {}).get('collections') or [])
    mine = [name for name in names if name.startswith(QDRANT_PREFIX + '_')]
    points = {}
    for name in mine:
        status, detail = qdrant(cfg, 'GET', '/collections/' + urllib.parse.quote(name, safe=''))
        result = detail.get('result') if isinstance(detail, dict) else None
        points[name] = result.get('points_count') if status == 200 and isinstance(result, dict) else None
    return {'server_total': len(names), 'sandbox': points}


# --------------------------------------------------------------------------- reads


def database_state():
    """Read-only view of the sandbox database: `absent`, or row counts and Alembic head."""
    if psql(f"SELECT 1 FROM pg_database WHERE datname = '{DATABASE}'") != '1':
        return 'absent'
    tables = set(psql("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").splitlines())
    counted = [name for name in COUNTED_TABLES if name in tables]
    rows = {}
    if counted:
        query = ' UNION ALL '.join(f'SELECT \'{name}\', count(*) FROM "{name}"' for name in counted)
        for line in psql(query).splitlines():
            name, _, count = line.rpartition('|')
            rows[name] = int(count)
    head = psql('SELECT version_num FROM alembic_version') if 'alembic_version' in tables else ''
    return {'rows': rows, 'alembic_head': head or None}


def inventory(cfg, env_file):
    """Read-only snapshot of the sandbox. Each source is read apart: one failure does not hide the others."""
    state = {
        'compose': compose_state(env_file),
        'containers': {'open-webui': container_state(CONTAINER), 'mock-llm': container_state(MOCK_CONTAINER)},
        'volume': VOLUME if volume_exists(VOLUME) else 'absent',
        'image': image_local(IMAGE),
    }
    try:
        state['database'] = database_state()
    except Exception as exc:  # an unreadable source is reported, not fatal
        state['database'] = f'unreadable: {exc}'
    try:
        state['qdrant'] = qdrant_collections(cfg)
    except Exception as exc:
        state['qdrant'] = f'unreadable: {exc}'
    try:
        status, payload = api(cfg, 'GET', '/health', timeout=15)
        health = {'http': status, 'ok': status == 200 and isinstance(payload, dict) and payload.get('status') is True}
        token, detail = admin_token(cfg, create=False)
        api_state = {'health': health, 'admin': detail}
        if token:
            knowledge = api_json(cfg, 'GET', '/api/v1/knowledge/?page=1', token=token, what='knowledge list')
            api_state['knowledge_total'] = knowledge.get('total') if isinstance(knowledge, dict) else None
            models = api_json(cfg, 'GET', '/api/models', token=token, what='model list')
            items = models.get('data') if isinstance(models, dict) else models
            api_state['models'] = sorted(str(item.get('id')) for item in items or [] if isinstance(item, dict))
        state['api'] = api_state
    except Exception as exc:
        state['api'] = f'unreadable: {exc}'
    return state


def digest(state):
    canonical = json.dumps(state, sort_keys=True, ensure_ascii=False, default=str).encode('utf-8')
    return 'sha256:' + hashlib.sha256(canonical).hexdigest()[:16]


def admin_token(cfg, create):
    """Sign the sandbox admin in. With `create`, sign it up when nobody exists yet (first account = admin)."""
    email = cfg['SANDBOX_ADMIN_EMAIL']
    password = cfg['SANDBOX_ADMIN_PASSWORD']
    status, payload = api(cfg, 'POST', '/api/v1/auths/signin', body={'email': email, 'password': password})
    if status == 200 and isinstance(payload, dict) and payload.get('token'):
        return payload['token'], 'signed in'
    if not create:
        return None, f'no admin session (HTTP {status})'
    status, payload = api(
        cfg,
        'POST',
        '/api/v1/auths/signup',
        body={'name': cfg.get('SANDBOX_ADMIN_NAME') or 'Admin', 'email': email, 'password': password},
    )
    if status == 200 and isinstance(payload, dict) and payload.get('token'):
        return payload['token'], 'created'
    detail = payload if isinstance(payload, str) else json.dumps(payload)[:200]
    raise RuntimeError(f'admin sign-up failed (HTTP {status}): {detail}')


# --------------------------------------------------------------------------- writes (apply only)


def multipart(field, filename, content):
    boundary = '----owui-sandbox-' + uuid.uuid4().hex
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        'Content-Type: text/plain\r\n\r\n'
    ).encode()
    tail = f'\r\n--{boundary}--\r\n'.encode()
    return head + content + tail, f'multipart/form-data; boundary={boundary}'


def wait_health(cfg, deadline_s=180):
    deadline = time.time() + deadline_s
    last = None
    while time.time() < deadline:
        status, payload = api(cfg, 'GET', '/health', timeout=10)
        last = status
        if status == 200 and isinstance(payload, dict) and payload.get('status') is True:
            return
        time.sleep(3)
    raise RuntimeError(f'the sandbox did not become healthy in {deadline_s} s (last HTTP {last})')


def seed_demo(cfg, token):
    """Recreate the demo set and return (knowledge_id, notes)."""
    notes = []
    # The first sign-up closes the sign-up (upstream behaviour): put the configured state back.
    admin_config = api_json(cfg, 'GET', '/api/v1/auths/admin/config', token=token, what='read admin config')
    admin_config['ENABLE_SIGNUP'] = cfg.get('SANDBOX_ENABLE_SIGNUP', 'true').lower() == 'true'
    admin_config['DEFAULT_USER_ROLE'] = cfg.get('SANDBOX_DEFAULT_USER_ROLE', 'pending')
    api_json(cfg, 'POST', '/api/v1/auths/admin/config', token=token, body=admin_config, what='write admin config')
    notes.append(f'sign-up {admin_config["ENABLE_SIGNUP"]}, new accounts: {admin_config["DEFAULT_USER_ROLE"]}')

    body = {'name': DEMO_KNOWLEDGE_NAME, 'description': DEMO_KNOWLEDGE_DESCRIPTION}
    grant = [{'principal_type': 'anyone', 'principal_id': '*', 'permission': 'read'}]
    status, payload = api(cfg, 'POST', '/api/v1/knowledge/create', token=token, body={**body, 'access_grants': grant})
    if status != 200 or not isinstance(payload, dict) or not payload.get('id'):
        status, payload = api(cfg, 'POST', '/api/v1/knowledge/create', token=token, body=body)
        notes.append('knowledge base created without a public read grant (the grant request was refused)')
    if status != 200 or not isinstance(payload, dict) or not payload.get('id'):
        detail = payload if isinstance(payload, str) else json.dumps(payload)[:200]
        raise RuntimeError(f'knowledge base creation failed (HTTP {status}): {detail}')
    knowledge_id = payload['id']

    upload, content_type = multipart('file', DEMO_FILE_NAME, (DEMO_FACT + '\n').encode('utf-8'))
    status, payload = api(
        cfg,
        'POST',
        '/api/v1/files/?process=true&process_in_background=false',
        token=token,
        body=upload,
        headers={'Content-Type': content_type},
        timeout=180,
    )
    if status != 200 or not isinstance(payload, dict) or not payload.get('id'):
        detail = payload if isinstance(payload, str) else json.dumps(payload)[:200]
        raise RuntimeError(f'demo document upload failed (HTTP {status}): {detail}')
    file_id = payload['id']

    deadline = time.time() + 120
    while True:
        status, payload = api(
            cfg,
            'POST',
            f'/api/v1/knowledge/{knowledge_id}/file/add',
            token=token,
            body={'file_id': file_id},
            timeout=120,
        )
        if status == 200:
            break
        if time.time() > deadline:
            detail = payload if isinstance(payload, str) else json.dumps(payload)[:200]
            raise RuntimeError(f'adding the document to the knowledge base failed (HTTP {status}): {detail}')
        time.sleep(3)
    return knowledge_id, notes


def chat(cfg, token, messages, files=None):
    payload = {'model': MOCK_MODEL, 'messages': messages, 'stream': False}
    if files:
        payload['files'] = files
    body = api_json(
        cfg, 'POST', '/api/chat/completions', token=token, body=payload, what='chat completion', timeout=120
    )
    choices = body.get('choices') if isinstance(body, dict) else None
    message = ((choices or [{}])[0] or {}).get('message') or {}
    return str(message.get('content') or '')


def verify(cfg, token, knowledge_id):
    checks = []
    status, _ = api(cfg, 'GET', '/health', timeout=30)
    checks.append(('/health answers 200', status == 200))
    models = api_json(cfg, 'GET', '/api/models', token=token, what='model list')
    items = models.get('data') if isinstance(models, dict) else models
    ids = {str(item.get('id')) for item in items or [] if isinstance(item, dict)}
    checks.append((f'the mock model {MOCK_MODEL} is listed', MOCK_MODEL in ids))
    checks.append((f'the embedding model {MOCK_EMBED_MODEL} is listed', MOCK_EMBED_MODEL in ids))
    answer = chat(cfg, token, [{'role': 'user', 'content': 'Contrôle du bac à sable'}])
    checks.append(('the mock answers MOCK-ECHO:', answer.startswith('MOCK-ECHO:')))
    answer = chat(
        cfg,
        token,
        [{'role': 'user', 'content': DEMO_QUESTION}],
        files=[{'type': 'collection', 'id': knowledge_id}],
    )
    checks.append(('the mock answers MOCK-RAG: with the demo knowledge base attached', answer.startswith('MOCK-RAG:')))
    return checks


# --------------------------------------------------------------------------- guards & main


def check_targets(cfg):
    """Refuse anything that is not the sandbox. Returns the list of refusals (empty = go)."""
    problems = []
    if DATABASE in TENANT_DATABASES or not QDRANT_PREFIX or QDRANT_PREFIX == 'open-webui':
        problems.append('the sandbox names collide with production (fix the constants)')
    text = COMPOSE_FILE.read_text(encoding='utf-8') if COMPOSE_FILE.is_file() else ''
    for needle in (
        f'container_name: {CONTAINER}',
        f'container_name: {MOCK_CONTAINER}',
        f'image: {IMAGE}',
        f'QDRANT_COLLECTION_PREFIX: {QDRANT_PREFIX}',
        f':5432/{DATABASE}',
        f'name: {VOLUME}',
    ):
        if needle not in text:
            problems.append(f'{COMPOSE_FILE.name} no longer carries `{needle}`')
    for key in REQUIRED_KEYS:
        if not cfg.get(key):
            problems.append(f'{key} is missing from the env file')
    url = urllib.parse.urlparse(cfg.get('SANDBOX_URL') or '')
    host = (url.hostname or '').lower()
    if url.scheme not in ('http', 'https') or not host:
        problems.append('SANDBOX_URL must be an http(s) URL')
    else:
        if host.endswith(PUBLIC_SUFFIX):
            problems.append(f'SANDBOX_URL points at {host}: a public name is never a sandbox target')
        if url.port in TENANT_PORTS:
            problems.append(f'SANDBOX_URL uses port {url.port}: a tenant port is never a sandbox port')
    return problems


def check_mock_dir(cfg):
    """The mock script must be there before compose starts: Docker would create an empty directory instead."""
    directory = Path(cfg.get('SANDBOX_MOCK_LLM_DIR', ''))
    if not directory.is_absolute():
        directory = ROOT / directory
    if not (directory / 'server.mjs').is_file():
        return [
            f'SANDBOX_MOCK_LLM_DIR holds no server.mjs: {directory} '
            '(groupe-owui-qa/mock-llm of a course repository checkout)'
        ]
    return []


def show_state(state):
    lines = [f'compose file: {state["compose"]}']
    lines.append('containers: ' + ', '.join(f'{name}={status}' for name, status in state['containers'].items()))
    lines.append(f'data volume {VOLUME}: {state["volume"]}')
    lines.append(f'image {IMAGE}: {state["image"]}')
    db = state['database']
    if isinstance(db, dict):
        rows = ', '.join(f'{name}={count}' for name, count in db['rows'].items()) or 'no table'
        lines.append(f'database {DATABASE}: {rows} (alembic {db["alembic_head"]})')
    else:
        lines.append(f'database {DATABASE}: {db}')
    qd = state['qdrant']
    if isinstance(qd, dict):
        mine = ', '.join(f'{name}={points}' for name, points in qd['sandbox'].items()) or 'none'
        lines.append(f'qdrant: {qd["server_total"]} collection(s) on the server, sandbox prefix: {mine}')
    else:
        lines.append(f'qdrant: {qd}')
    api_state = state['api']
    shown = json.dumps(api_state, ensure_ascii=False) if isinstance(api_state, dict) else api_state
    lines.append(f'api: {shown}')
    return '\n'.join(lines)


def describe_plan(cfg):
    actions = [
        f'docker compose -p {PROJECT} -f {COMPOSE_FILE.name} --env-file <file> down',
        f'docker volume rm {VOLUME}  (when present)',
        f'psql on {POSTGRES_CONTAINER}: DROP DATABASE IF EXISTS {DATABASE}, '
        f'CREATE DATABASE {DATABASE} OWNER {POSTGRES_USER} (UTF8, C, template0), GRANT ALL',
        f'Qdrant: DELETE every collection named {QDRANT_PREFIX}_*',
        'docker compose up -d --wait   (the schema is created by the migrations at startup)',
        f'sign the admin {cfg["SANDBOX_ADMIN_EMAIL"]} up as the first account, reopen sign-up as configured',
        f'recreate the demo knowledge base `{DEMO_KNOWLEDGE_NAME}` with {DEMO_FILE_NAME}',
        'verify /health, the model list, one MOCK-ECHO and one MOCK-RAG answer',
    ]
    return '\n'.join(f'  {index}. {action}' for index, action in enumerate(actions, 1))


def plan(cfg, env_file):
    state = inventory(cfg, env_file)
    print('\n' + show_state(state))
    print(f'\nstate fingerprint: {digest(state)}')
    for problem in check_mock_dir(cfg):
        print(f'warning (apply refuses): {problem}')
    print('\napply would run:')
    print(describe_plan(cfg))
    return 0


def apply(cfg, env_file):
    extra = check_mock_dir(cfg)
    if extra:
        for problem in extra:
            print(f'  REFUSED: {problem}')
        return 2
    before = inventory(cfg, env_file)
    print(f'before: {digest(before)}')

    print('1/7 stopping and removing the sandbox containers')
    compose(env_file, 'down')
    print('2/7 removing the data volume')
    if volume_exists(VOLUME):
        run(['docker', 'volume', 'rm', VOLUME], 'docker volume rm')
    print('3/7 recreating the database')
    psql(
        f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{DATABASE}' "
        'AND pid <> pg_backend_pid()'
    )
    psql(f'DROP DATABASE IF EXISTS {DATABASE}')
    psql(
        f'CREATE DATABASE {DATABASE} OWNER {POSTGRES_USER} '
        "ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C' TEMPLATE template0"
    )
    psql(f'GRANT ALL PRIVILEGES ON DATABASE {DATABASE} TO {POSTGRES_USER}')
    print('4/7 deleting the Qdrant collections of the sandbox')
    collections = qdrant_collections(cfg)['sandbox']
    for name in collections:
        status, payload = qdrant(cfg, 'DELETE', '/collections/' + urllib.parse.quote(name, safe=''))
        if status != 200:
            raise RuntimeError(f'Qdrant refused to delete {name} (HTTP {status})')
    print(f'    {len(collections)} collection(s) deleted')
    print('5/7 starting the sandbox')
    compose(env_file, 'up', '-d', '--wait')
    wait_health(cfg)
    print('6/7 demo set')
    token, detail = admin_token(cfg, create=True)
    print(f'    admin {cfg["SANDBOX_ADMIN_EMAIL"]}: {detail}')
    knowledge_id, notes = seed_demo(cfg, token)
    for note in notes:
        print(f'    {note}')
    print('7/7 checks')
    checks = verify(cfg, token, knowledge_id)
    for label, ok in checks:
        print(f'    [{"OK" if ok else "FAIL"}] {label}')
    after = inventory(cfg, env_file)
    print(f'\nafter: {digest(after)}')
    return 0 if all(ok for _, ok in checks) else 1


def main():
    cfg = load_env(ENV_FILE)
    print(f'sandbox reset — mode {ARGS.mode} — env file {ENV_FILE}')
    for key in SECRET_KEYS:
        if key in cfg:
            print(f'  {key}: {fingerprint(cfg[key])}')
    problems = check_targets(cfg)
    if problems:
        for problem in problems:
            print(f'  REFUSED: {problem}')
        return 2
    return plan(cfg, ENV_FILE) if ARGS.mode == 'plan' else apply(cfg, ENV_FILE)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except RuntimeError as error:
        print(f'error: {error}', file=sys.stderr)
        sys.exit(3)
