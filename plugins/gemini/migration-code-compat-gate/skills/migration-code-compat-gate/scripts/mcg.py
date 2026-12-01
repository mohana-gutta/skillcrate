#!/usr/bin/env python3
'''mcg: check whether a Postgres migration breaks the code still deployed.

Standard library only. Reads code from git objects at the deployed ref with
hardened, read-only git commands. Never modifies the repository.
'''
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

VERSION = '0.1.0'
SCHEMA_VERSION = 1
TIMEOUT = 60
MAX_MIGRATION_BYTES = 5 * 1024 * 1024
REF_RE = re.compile(r'^[A-Za-z0-9._/@^~][A-Za-z0-9._/@^~-]*$')
DEFAULT_CONFIG = {'ignore_paths': ['migrations/', 'db/migrate/'], 'max_hits': 2000}
MAX_REFS_REPORTED = 100

IDENT = r'(?:"[^"]+"|[A-Za-z_][\w$]*)'
QNAME = IDENT + r'(?:\s*\.\s*' + IDENT + r')?'
FLAGS = re.I | re.S
ALTER_RE = re.compile(r'^\s*alter\s+table\s+(?:if\s+exists\s+)?(?:only\s+)?(?P<t>' + QNAME + r')\s+(?P<rest>.+)$', FLAGS)
DROP_TABLE_RE = re.compile(r'^\s*drop\s+table\s+(?:if\s+exists\s+)?(?P<ts>.+?)(?:\s+(?:cascade|restrict))?\s*$', FLAGS)
RENAME_TABLE_RE = re.compile(r'^rename\s+to\s+(?P<n>' + IDENT + r')\s*$', FLAGS)
RENAME_COL_RE = re.compile(r'^rename\s+(?:column\s+)?(?P<a>' + IDENT + r')\s+to\s+(?P<b>' + IDENT + r')\s*$', FLAGS)
DROP_COL_RE = re.compile(r'^drop\s+(?P<kw>column\s+)?(?:if\s+exists\s+)?(?P<c>' + IDENT + r')', FLAGS)
SET_NN_RE = re.compile(r'^alter\s+(?:column\s+)?(?P<c>' + IDENT + r')\s+set\s+not\s+null\b', FLAGS)
TYPE_RE = re.compile(r'^alter\s+(?:column\s+)?(?P<c>' + IDENT + r')\s+(?:set\s+data\s+)?type\s+', FLAGS)
ADD_COL_RE = re.compile(r'^add\s+(?:column\s+)?(?:if\s+not\s+exists\s+)?(?P<c>' + IDENT + r')\s+(?P<rest>.+)$', FLAGS)
NOT_NULL_RE = re.compile(r'\bnot\s+null\b', re.I)
HAS_DEFAULT_RE = re.compile(r'\b(default|generated|serial|bigserial|smallserial)\b', re.I)
NON_COLUMN_WORDS = {'constraint', 'primary', 'foreign', 'unique', 'check', 'exclude'}

SQLCTX = re.compile(r'\b(select|from|join|insert|update|delete|into|table|where)\b', re.I)
COMMENT = re.compile(r'^\s*(#|//|--|\*|/\*)')
WRITE = re.compile(r'insert|create|\.add\(|save|upsert|\bnew\s+\w+\(', re.I)
TABLE_MODE = {'drop_table', 'rename_table', 'add_not_null_column'}
WRITE_ONLY = {'add_not_null_column', 'set_not_null'}

PLAN = {
    'drop_table': [
        ('N', 'Remove every read and write of {o} from the code and deploy.'),
        ('N+1', 'Drop {o} once release N is the oldest version still running.')],
    'rename_table': [
        ('N', 'Create the new table (or a view with the old name) and dual-write; keep the old name working.'),
        ('N+1', 'Switch all reads and writes of {o} to the new name and backfill.'),
        ('N+2', 'Drop the old name once no running version uses it.')],
    'rename_column': [
        ('N', 'Add the new column next to {o}; write to both; backfill existing rows.'),
        ('N+1', 'Move all reads of {o} to the new column.'),
        ('N+2', 'Drop {o} once no running version uses it.')],
    'drop_column': [
        ('N', 'Stop reading and writing {o} in the code and deploy.'),
        ('N+1', 'Drop {o} once release N is the oldest version still running.')],
    'alter_type': [
        ('N', 'Add a new column with the target type next to {o}; dual-write; backfill.'),
        ('N+1', 'Move reads of {o} to the new column.'),
        ('N+2', 'Drop the old column once no running version uses it.')],
    'set_not_null': [
        ('N', 'Make all writers of {o} always set a value; backfill existing NULLs.'),
        ('N+1', 'Add the NOT NULL constraint (use a NOT VALID check constraint first on large tables).')],
    'add_not_null_column': [
        ('N', 'Add the column as nullable or with a DEFAULT; deploy writers that set it; backfill.'),
        ('N+1', 'Add the NOT NULL constraint once no running version inserts without it.')],
}


class UsageError(Exception):
    pass


class GitError(Exception):
    pass


def dec(b):
    return b.decode('utf-8', 'replace')


def clean(s):
    s = re.sub(r'[\x00-\x08\x0a-\x1f\x7f]', '', s)
    return s.strip()[:200]


def esc(s):
    s = str(s)
    for ch in '\\`|<>[]':
        s = s.replace(ch, '\\' + ch)
    return s


def git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0')
    cmd = ['git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull,
           '-C', str(repo), *args]
    try:
        return subprocess.run(cmd, capture_output=True, env=env, timeout=TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise GitError('git timed out: ' + ' '.join(args[:2])) from exc
    except FileNotFoundError as exc:
        raise UsageError('git is not installed') from exc


def verify_ref(repo, ref):
    if not isinstance(ref, str) or not REF_RE.match(ref) or '..' in ref:
        raise UsageError('invalid ref: %r' % (ref,))
    p = git(repo, 'rev-parse', '--verify', '--quiet', '--end-of-options', ref + '^{commit}')
    sha = dec(p.stdout).strip()
    return sha if p.returncode == 0 and sha else None


def resolve_deployed(repo, explicit):
    warnings = []
    if explicit:
        sha = verify_ref(repo, explicit)
        if not sha:
            raise UsageError('deployed ref not found: ' + explicit)
        return explicit, sha, '--deployed-ref', warnings
    env_ref = os.environ.get('MCG_DEPLOYED_REF')
    if env_ref:
        sha = verify_ref(repo, env_ref)
        if not sha:
            raise UsageError('MCG_DEPLOYED_REF not found: ' + env_ref)
        return env_ref, sha, 'MCG_DEPLOYED_REF', warnings
    p = git(repo, 'describe', '--tags', '--abbrev=0', 'HEAD')
    if p.returncode == 0:
        tag = dec(p.stdout).strip()
        try:
            sha = verify_ref(repo, tag)
        except UsageError:
            sha = None
        if sha:
            return tag, sha, 'latest-tag', warnings
    sha = verify_ref(repo, 'origin/main')
    if sha:
        warnings.append('no release tag found; falling back to origin/main. Confirm this is what is deployed.')
        return 'origin/main', sha, 'fallback-origin/main', warnings
    raise UsageError('cannot determine the deployed ref; pass --deployed-ref')


def load_config(repo, base_sha):
    cfg = {'ignore_paths': list(DEFAULT_CONFIG['ignore_paths']), 'max_hits': DEFAULT_CONFIG['max_hits']}
    warnings = []
    raw = None
    if base_sha:
        p = git(repo, 'show', base_sha + ':./.mcg.toml')
        if p.returncode == 0:
            raw = p.stdout
    else:
        f = Path(repo) / '.mcg.toml'
        if f.is_file():
            raw = f.read_bytes()
    if raw is None:
        return cfg, warnings
    if tomllib is None:
        warnings.append('.mcg.toml ignored: Python >= 3.11 required to read it')
        return cfg, warnings
    try:
        data = tomllib.loads(dec(raw))
    except tomllib.TOMLDecodeError as exc:
        raise UsageError('invalid .mcg.toml: %s' % exc)
    for key, val in data.items():
        if key == 'ignore_paths':
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise UsageError('ignore_paths must be a list of strings')
            cfg['ignore_paths'] += [x for x in val if x]
        elif key == 'max_hits':
            if not isinstance(val, int) or isinstance(val, bool) or val < 1:
                raise UsageError('max_hits must be a positive integer')
            cfg['max_hits'] = val
        else:
            warnings.append('unknown config key ignored: ' + str(key)[:50])
    return cfg, warnings


def gather_migrations(repo, paths, base):
    items = []
    if base:
        bsha = verify_ref(repo, base)
        if not bsha:
            raise UsageError('base ref not found: ' + base)
        p = git(repo, 'diff', '--name-only', '-z', '--relative', '--no-textconv', '--no-ext-diff',
                '--diff-filter=AM', bsha, 'HEAD', '--')
        if p.returncode != 0:
            raise GitError('git diff failed: ' + dec(p.stderr)[:200])
        for name in dec(p.stdout).split('\0'):
            if name.lower().endswith('.sql'):
                s = git(repo, 'show', 'HEAD:./' + name)
                if s.returncode == 0 and len(s.stdout) <= MAX_MIGRATION_BYTES:
                    items.append((name, dec(s.stdout)))
        return items, bsha
    for raw in paths:
        pth = Path(raw)
        files = sorted(pth.rglob('*.sql')) if pth.is_dir() else [pth]
        for f in files:
            if not f.is_file():
                raise UsageError('not a file: %s' % f)
            if f.stat().st_size > MAX_MIGRATION_BYTES:
                raise UsageError('migration file too large: %s' % f)
            items.append((str(f), f.read_text(encoding='utf-8', errors='replace')))
    return items, None


# ---------------------------------------------------------------- DDL

def strip_comments(sql):
    sql = re.sub(r'/\*.*?\*/', ' ', sql, flags=re.S)
    return re.sub(r'--[^\n]*', ' ', sql)


def split_top(s, sep):
    out, cur, depth, quote = [], [], 0, None
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in '\'"':
            quote = ch
        elif ch == '(':
            depth += 1
        elif ch == ')':
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            out.append(''.join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append(''.join(cur))
    return out


def unq(i):
    return i[1:-1] if i.startswith('"') else i.lower()


def last_ident(s):
    parts = re.findall(IDENT, s)
    return unq(parts[-1]) if parts else None


def _change(kind, table, column, mig, stmt):
    obj = table + ('.' + column if column else '')
    return {'object': obj, 'table': table, 'column': column, 'change': kind,
            'migration': mig, 'statement': clean(' '.join(stmt.split()))}


def classify_sql(text, migration='<input>'):
    changes, unclassified = [], []
    for stmt in split_top(strip_comments(text), ';'):
        stmt = stmt.strip()
        if not stmt:
            continue
        m = DROP_TABLE_RE.match(stmt)
        if m:
            for t in split_top(m.group('ts'), ','):
                name = last_ident(t)
                if name:
                    changes.append(_change('drop_table', name, None, migration, stmt))
            continue
        m = ALTER_RE.match(stmt)
        if not m:
            continue
        table = last_ident(m.group('t'))
        for action in split_top(m.group('rest'), ','):
            action = action.strip()
            if not action:
                continue
            found = _classify_action(action, table, migration, stmt)
            if found:
                changes.append(found)
            else:
                unclassified.append(clean(' '.join(('ALTER TABLE ' + table + ' ' + action).split())))
    return changes, unclassified


def _classify_action(action, table, mig, stmt):
    if RENAME_TABLE_RE.match(action):
        return _change('rename_table', table, None, mig, stmt)
    m = RENAME_COL_RE.match(action)
    if m:
        return _change('rename_column', table, unq(m.group('a')), mig, stmt)
    m = DROP_COL_RE.match(action)
    if m:
        col = unq(m.group('c'))
        if m.group('kw') or col not in ('constraint',):
            return _change('drop_column', table, col, mig, stmt)
        return None
    m = SET_NN_RE.match(action)
    if m:
        return _change('set_not_null', table, unq(m.group('c')), mig, stmt)
    m = TYPE_RE.match(action)
    if m:
        return _change('alter_type', table, unq(m.group('c')), mig, stmt)
    m = ADD_COL_RE.match(action)
    if m:
        col = unq(m.group('c'))
        rest = m.group('rest')
        if col in NON_COLUMN_WORDS:
            return None
        if NOT_NULL_RE.search(rest) and not HAS_DEFAULT_RE.search(rest):
            return _change('add_not_null_column', table, col, mig, stmt)
    return None


# ---------------------------------------------------------------- scan

def grep_term(repo, sha, term, ignore_case, max_hits):
    args = ['grep', '-n', '-I', '-F', '-w', '--no-textconv', '--no-color']
    if ignore_case:
        args.append('-i')
    args += ['-e', term, sha, '--', '.']
    try:
        p = git(repo, *args)
    except GitError as exc:
        return [], False, str(exc)
    if p.returncode == 1:
        return [], False, None
    if p.returncode != 0:
        return [], False, 'git grep failed: ' + dec(p.stderr)[:200].strip()
    hits, prefix = [], sha + ':'
    for raw in dec(p.stdout).splitlines():
        if not raw.startswith(prefix):
            continue
        parts = raw[len(prefix):].split(':', 2)
        if len(parts) < 3 or not parts[1].isdigit():
            continue
        hits.append((parts[0], int(parts[1]), parts[2]))
        if len(hits) >= max_hits:
            return hits, True, None
    return hits, False, None


def find_aliases(repo, sha, table, table_hits):
    '''ORM model names whose explicit table name equals `table`.'''
    t = re.escape(table)
    pat = re.compile(r'(?:__tablename__|db_table)\s*=\s*[\x27"]' + t + r'[\x27"]|@@map\(\s*"' + t
                     + r'"\s*\)|pgTable\(\s*[\x27"]' + t + r'[\x27"]')
    aliases, files_read = set(), 0
    for path, line, text in table_hits:
        if not pat.search(text):
            continue
        m = re.search(r'(?:const|let|var)\s+(\w+)\s*=\s*pgTable', text)
        if m:
            aliases.add(m.group(1))
            continue
        if files_read >= 20:
            break
        files_read += 1
        p = git(repo, 'show', sha + ':./' + path)
        if p.returncode != 0:
            continue
        lines = dec(p.stdout).splitlines()
        for i in range(min(line, len(lines)) - 2, -1, -1):
            mm = re.match(r'\s*(?:class|model)\s+(\w+)', lines[i])
            if mm and mm.group(1) != 'Meta':
                aliases.add(mm.group(1))
                break
    return {a for a in aliases if len(a) >= 3 and a.lower() != table}


def scan_change(repo, sha, ch, cfg, state):
    table, col, kind = ch['table'], ch['column'], ch['change']
    reasons = []

    def grep(term, ic):
        key = (term, ic)
        if key not in state['cache']:
            state['cache'][key] = grep_term(repo, sha, term, ic, cfg['max_hits'])
        hits, trunc, err = state['cache'][key]
        if err:
            reasons.append(err)
        if trunc:
            reasons.append('scan truncated at %d hits for %r' % (cfg['max_hits'], term))
        kept = []
        for h in hits:
            if any(p in h[0] for p in cfg['ignore_paths']):
                state['ignored'] += 1
            else:
                kept.append(h)
        return kept

    table_hits = grep(table, True)
    aliases = find_aliases(repo, sha, table, table_hits)
    alias_hits = []
    for a in sorted(aliases):
        alias_hits += grep(a, False)
    table_files = {h[0] for h in table_hits} | {h[0] for h in alias_hits}

    cands = []
    if kind in TABLE_MODE:
        for p, l, tx in table_hits:
            cands.append((p, l, tx, 'sql-or-code', 'high' if SQLCTX.search(tx) else 'medium'))
        for p, l, tx in alias_hits:
            cands.append((p, l, tx, 'orm-model', 'medium'))
    else:
        for p, l, tx in grep(col, True):
            if p in table_files:
                conf = 'high' if SQLCTX.search(tx) else 'medium'
            else:
                conf = 'low'
            cands.append((p, l, tx, 'column', conf))

    refs, seen = [], set()
    for p, l, tx, k, conf in cands:
        if kind in WRITE_ONLY and not WRITE.search(tx):
            continue
        if COMMENT.match(tx):
            conf = 'low'
        if (p, l, k) in seen:
            continue
        seen.add((p, l, k))
        refs.append({'file': p, 'line': l, 'snippet': clean(tx), 'kind': k, 'confidence': conf})
    refs.sort(key=lambda r: (r['file'], r['line']))
    strong = [r for r in refs if r['confidence'] != 'low']
    if strong:
        verdict = 'BREAKS_OLD_VERSION'
    elif refs:
        verdict = 'UNKNOWN'
        reasons.append('only low-confidence matches (comments, or files not tied to the table)')
    elif reasons:
        verdict = 'UNKNOWN'
    else:
        verdict = 'NO_REFERENCES_FOUND'

    plan = []
    if verdict == 'BREAKS_OLD_VERSION':
        cites = ['%s:%d' % (r['file'], r['line']) for r in strong[:10]]
        for rel, step in PLAN[kind]:
            plan.append({'release': rel, 'step': step.format(o=ch['object']), 'cites': cites})
    out = dict(ch)
    out.update({'verdict': verdict, 'references_total': len(refs),
                'references': refs[:MAX_REFS_REPORTED],
                'unknown_reasons': sorted(set(reasons)), 'aliases': sorted(aliases), 'plan': plan})
    return out


def analyze(repo, paths, base, deployed):
    repo = str(repo)
    if base and paths:
        raise UsageError('use either --migrations or --base, not both')
    if not base and not paths:
        raise UsageError('provide --migrations or --base')
    ref, sha, source, warnings = resolve_deployed(repo, deployed)
    items, base_sha = gather_migrations(repo, paths, base)
    cfg, cw = load_config(repo, base_sha)
    warnings += cw
    changes, unclassified = [], []
    for name, text in items:
        c, u = classify_sql(text, name)
        changes += c
        unclassified += u
    state = {'cache': {}, 'ignored': 0}
    results = [scan_change(repo, sha, ch, cfg, state) for ch in changes]
    verdicts = [r['verdict'] for r in results]
    if 'BREAKS_OLD_VERSION' in verdicts:
        overall = 'BREAKS_OLD_VERSION'
    elif 'UNKNOWN' in verdicts:
        overall = 'UNKNOWN'
    elif results:
        overall = 'NO_REFERENCES_FOUND'
    else:
        overall = 'NO_BREAKING_CHANGES_DETECTED'
    return {
        'schema_version': SCHEMA_VERSION,
        'tool_version': VERSION,
        'deployed_ref': {'ref': ref, 'sha': sha, 'source': source},
        'migration_files': [n for n, _ in items],
        'verdict': overall,
        'changes': results,
        'warnings': warnings,
        'coverage': {
            'scanner': 'git grep fixed-string, word match, at the deployed ref',
            'orm_aliases': ['django db_table', 'sqlalchemy __tablename__', 'prisma @@map', 'drizzle pgTable'],
            'ignore_paths': cfg['ignore_paths'],
            'ignored_hits': state['ignored'],
            'unclassified_actions': unclassified[:50],
            'limitations': [
                'dynamic SQL, query builders and other repositories are not visible',
                'NO_REFERENCES_FOUND is not proof of safety',
                'SQL statement splitting is regex based, not a Postgres parser'],
        },
    }


def render_md(rep):
    d = rep['deployed_ref']
    lines = ['# Migration compatibility report', '',
             'Deployed ref: `%s` (%s) via %s' % (esc(d['ref']), d['sha'][:12], d['source']),
             'Overall verdict: **%s**' % rep['verdict'], '']
    for w in rep['warnings']:
        lines.append('- WARNING: ' + esc(w))
    for ch in rep['changes']:
        lines += ['', '## %s `%s`: %s' % (ch['change'], esc(ch['object']), ch['verdict']),
                  'Migration: %s' % esc(ch['migration'])]
        if ch['aliases']:
            lines.append('ORM aliases: ' + ', '.join(esc(a) for a in ch['aliases']))
        for r in ch['references']:
            lines.append('- %s:%d [%s/%s] `%s`' % (esc(r['file']), r['line'], r['kind'],
                                                  r['confidence'], esc(r['snippet'])))
        if ch['references_total'] > len(ch['references']):
            lines.append('- ... %d more references' % (ch['references_total'] - len(ch['references'])))
        for reason in ch['unknown_reasons']:
            lines.append('- UNKNOWN reason: ' + esc(reason))
        for step in ch['plan']:
            lines.append('- Plan, release %s: %s (see %s)' % (step['release'], esc(step['step']),
                                                           esc(', '.join(step['cites']))))
    cov = rep['coverage']
    lines += ['', '## Coverage and limits',
              'Ignored paths: %s (%d hits ignored)' % (esc(', '.join(cov['ignore_paths'])), cov['ignored_hits'])]
    lines += ['- ' + esc(x) for x in cov['limitations']]
    return '\n'.join(lines) + '\n'


def exit_code(verdict, fail_on):
    if fail_on == 'never':
        return 0
    if verdict == 'BREAKS_OLD_VERSION':
        return 1
    if verdict == 'UNKNOWN' and fail_on == 'unknown':
        return 2
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='mcg')
    sub = ap.add_subparsers(dest='cmd', required=True)
    ck = sub.add_parser('check', help='analyze migrations against the deployed ref')
    ck.add_argument('--repo', default='.')
    ck.add_argument('--migrations', nargs='+', default=[])
    ck.add_argument('--base')
    ck.add_argument('--deployed-ref')
    ck.add_argument('--format', choices=['md', 'json'], default='md')
    ck.add_argument('--fail-on', choices=['breaks', 'unknown', 'never'], default='breaks')
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code else 0
    try:
        rep = analyze(args.repo, args.migrations, args.base, args.deployed_ref)
    except (UsageError, GitError) as exc:
        print('mcg: %s' % exc, file=sys.stderr)
        return 3
    if args.format == 'json':
        print(json.dumps(rep, indent=2))
    else:
        sys.stdout.write(render_md(rep))
    return exit_code(rep['verdict'], args.fail_on)


if __name__ == '__main__':
    sys.exit(main())
