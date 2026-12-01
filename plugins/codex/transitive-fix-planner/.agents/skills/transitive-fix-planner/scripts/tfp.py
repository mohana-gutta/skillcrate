#!/usr/bin/env python3
'''transitive-fix-planner: offline, read-only planner for stuck transitive dependency alerts.

Subcommands: analyze, pr-check. Reads npm package-lock.json (lockfileVersion 2 or 3).
Every statement in the report is typed fact, assumption or forecast.
'''
import argparse
import json
import os
import sys
import time
import re
from collections import deque

SCHEMA_VERSION = 1
MAX_BYTES = 50 * 1024 * 1024
MAX_NODES = 200000
MAX_PATHS = 50
MAX_DEPTH = 40
TIME_LIMIT = 10.0
KINDS = ('fact', 'assumption', 'forecast')
SEVERITIES = ('low', 'moderate', 'medium', 'high', 'critical')
OTHER_LOCKS = ('pnpm-lock.yaml', 'yarn.lock', 'npm-shrinkwrap.json', 'bun.lockb', 'bun.lock')
SECTIONS = ('dependencies', 'devDependencies', 'optionalDependencies')

NAME_RE = re.compile('^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$')
VER_RE = re.compile('^v?([0-9]+)[.]([0-9]+)[.]([0-9]+)(?:-([0-9A-Za-z.-]+))?(?:[+][0-9A-Za-z.-]+)?$')
PART_RE = re.compile('^v?([0-9]+|[xX*])(?:[.]([0-9]+|[xX*]))?(?:[.]([0-9]+|[xX*]))?(?:-([0-9A-Za-z.-]+))?(?:[+][0-9A-Za-z.-]+)?$')
_BIDI = set(chr(c) for c in list(range(0x200B, 0x2010)) + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A)))
_PATH_CHARS = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@._~/-')
_OPS = ('>=', '<=', '>', '<', '=', '^', '~>', '~')


class ToolError(Exception):
    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message


class RangeError(Exception):
    pass


# ---------------------------------------------------------------- sanitizing

def clean(text, limit=300):
    out = ''.join(ch for ch in str(text) if ch.isprintable() and ch not in _BIDI)
    return out[:limit]


def safe_name(n):
    if isinstance(n, str) and len(n) <= 214 and NAME_RE.match(n):
        return n
    return '<invalid-name>'


def safe_ver(v):
    if isinstance(v, str) and len(v) <= 64 and VER_RE.match(v):
        return v
    return '<invalid-version>'


def safe_range(r):
    return clean(r, 100) if valid_range(r) else '<non-semver-range>'


def safe_path(p):
    if isinstance(p, str) and len(p) <= 500 and all(c in _PATH_CHARS for c in p):
        return p if p else '<root>'
    return '<unprintable-path>'


def st(kind, text):
    return {'kind': kind, 'text': clean(text)}


# -------------------------------------------------------------------- semver

def _key(v):
    m = VER_RE.match(v)
    if not m:
        raise RangeError(v)
    pre = m.group(4)
    if pre is None:
        p = (1,)
    else:
        ids = tuple((0, int(i)) if i.isdigit() else (1, i) for i in pre.split('.'))
        p = (0, ids)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), p)


def _partial(s):
    m = PART_RE.match(s)
    if not m:
        raise RangeError(s)
    out = []
    for g in m.groups()[:3]:
        if g is None or g in ('x', 'X', '*'):
            break
        out.append(int(g))
    return out, m.group(4)


def _bound(parts, pre):
    padded = list(parts) + [0] * (3 - len(parts))
    if pre is None or len(parts) < 3:
        p = (1,)
    else:
        p = _key('0.0.0-' + pre)[3]
    return (padded[0], padded[1], padded[2], p)


def _bump(parts):
    if len(parts) == 1:
        return [parts[0] + 1]
    return [parts[0], parts[1] + 1]


def _comps(tok):
    op = ''
    for cand in _OPS:
        if tok.startswith(cand):
            op = cand
            break
    parts, pre = _partial(tok[len(op):])
    n = len(parts)
    if n == 0:
        return []
    if op in ('', '='):
        if n == 3:
            return [('=', _bound(parts, pre))]
        return [('>=', _bound(parts, None)), ('<', _bound(_bump(parts), None))]
    if op == '^':
        if parts[0] > 0 or n == 1:
            upper = [parts[0] + 1]
        elif n == 2 or parts[1] > 0:
            upper = [0, parts[1] + 1]
        else:
            upper = [0, 0, parts[2] + 1]
        return [('>=', _bound(parts, pre)), ('<', _bound(upper, None))]
    if op in ('~', '~>'):
        upper = [parts[0] + 1] if n == 1 else [parts[0], parts[1] + 1]
        return [('>=', _bound(parts, pre)), ('<', _bound(upper, None))]
    if op == '>=':
        return [('>=', _bound(parts, pre))]
    if op == '>':
        if n == 3:
            return [('>', _bound(parts, pre))]
        return [('>=', _bound(_bump(parts), None))]
    if op == '<':
        return [('<', _bound(parts, pre))]
    if op == '<=':
        if n == 3:
            return [('<=', _bound(parts, pre))]
        return [('<', _bound(_bump(parts), None))]
    raise RangeError(tok)


def _ok(k, op, b):
    if op == '=':
        return k == b
    if op == '>=':
        return k >= b
    if op == '>':
        return k > b
    if op == '<':
        return k < b
    return k <= b


def _merge_tokens(toks):
    merged = []
    i = 0
    while i < len(toks):
        if i + 2 < len(toks) + 0 and toks[i + 1] == '-' and i + 2 <= len(toks) - 1:
            merged.append('>=' + toks[i])
            merged.append('<=' + toks[i + 2])
            i += 3
        elif toks[i] in _OPS and i + 1 < len(toks):
            merged.append(toks[i] + toks[i + 1])
            i += 2
        else:
            merged.append(toks[i])
            i += 1
    return merged


def satisfies(version, rng):
    '''True/False, or None when the version or range is not plain semver.'''
    if not isinstance(version, str) or not isinstance(rng, str) or len(rng) > 200:
        return None
    try:
        k = _key(version)
        for alt in rng.split('||'):
            comps = []
            for t in _merge_tokens(alt.split()):
                comps.extend(_comps(t))
            if all(_ok(k, op, b) for op, b in comps):
                return True
        return False
    except RangeError:
        return None


def valid_range(r):
    return isinstance(r, str) and len(r) <= 200 and satisfies('0.0.0', r) is not None


# ------------------------------------------------------------------- file IO

def read_json(path, root):
    real = os.path.realpath(path)
    rr = os.path.realpath(root)
    try:
        inside = os.path.commonpath([real, rr]) == rr
    except ValueError:
        inside = False
    if not inside:
        raise ToolError(5, 'refusing to read a path outside the repository root')
    if not os.path.isfile(real):
        raise ToolError(2, 'missing file: ' + clean(os.path.basename(path), 80))
    if os.path.getsize(real) > MAX_BYTES:
        raise ToolError(6, 'file exceeds size limit: ' + clean(os.path.basename(path), 80))
    try:
        with open(real, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except (ValueError, OSError):
        raise ToolError(5, 'invalid JSON in ' + clean(os.path.basename(path), 80))
    if not isinstance(data, dict):
        raise ToolError(5, 'expected a JSON object in ' + clean(os.path.basename(path), 80))
    return data


def read_explicit(path):
    if os.path.islink(path):
        raise ToolError(5, 'refusing to follow a symlink: ' + clean(os.path.basename(path), 80))
    return read_json(path, os.path.dirname(os.path.realpath(path)))


# --------------------------------------------------------------------- graph

def _resolve(nodes, path, dep):
    base = path
    while True:
        cand = (base + '/' if base else '') + 'node_modules/' + dep
        if cand in nodes:
            return cand
        if base == '':
            return None
        idx = base.rfind('/node_modules/')
        base = base[:idx] if idx != -1 else ''


def build_graph(lock):
    if not isinstance(lock.get('packages'), dict) or lock.get('lockfileVersion') not in (2, 3):
        raise ToolError(4, 'unsupported lockfile: only package-lock.json lockfileVersion 2 or 3 is supported')
    pk = lock['packages']
    if len(pk) > MAX_NODES:
        raise ToolError(6, 'lockfile has too many packages')
    if '' not in pk or not isinstance(pk[''], dict):
        raise ToolError(5, 'lockfile has no root package entry')
    nodes = {}
    for p, m in pk.items():
        if not isinstance(m, dict) or m.get('link'):
            continue
        nm = m.get('name') if isinstance(m.get('name'), str) else p.rsplit('node_modules/', 1)[-1]
        ver = m.get('version') if isinstance(m.get('version'), str) else None
        nodes[p] = {'name': nm, 'version': ver, 'meta': m}
    incoming = {}
    outgoing = {}
    for p in sorted(nodes):
        kinds = ['dependencies', 'optionalDependencies', 'peerDependencies']
        if p == '':
            kinds.append('devDependencies')
        seen = set()
        for kind in kinds:
            deps = nodes[p]['meta'].get(kind)
            if not isinstance(deps, dict):
                continue
            for dn in sorted(deps):
                rg = deps[dn]
                if dn in seen or not isinstance(rg, str):
                    continue
                seen.add(dn)
                to = _resolve(nodes, p, dn)
                e = {'from': p, 'name': dn, 'range': rg, 'to': to, 'kind': kind}
                outgoing.setdefault(p, []).append(e)
                if to is not None:
                    incoming.setdefault(to, []).append(e)
    return nodes, incoming, outgoing


def _reach(outgoing, runtime_only):
    seen = set()
    stack = []
    for e in outgoing.get('', []):
        if runtime_only and e['kind'] == 'devDependencies':
            continue
        if e['to'] is not None:
            stack.append(e['to'])
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        for e in outgoing.get(n, []):
            if e['to'] is not None:
                stack.append(e['to'])
    return seen


def _label(nodes, p):
    if p == '':
        return '<root>'
    return safe_name(nodes[p]['name']) + '@' + safe_ver(nodes[p]['version'])


def enum_paths(nodes, incoming, target, deadline):
    out = []
    trunc = False
    stack = [(target, [target])]
    while stack:
        if time.monotonic() > deadline:
            raise ToolError(6, 'time limit exceeded while enumerating paths')
        node, trail = stack.pop()
        if node == '':
            out.append([_label(nodes, x) for x in reversed(trail)])
            if len(out) >= MAX_PATHS:
                trunc = bool(stack)
                break
            continue
        if len(trail) > MAX_DEPTH:
            trunc = True
            continue
        for e in incoming.get(node, []):
            if e['from'] in trail:
                continue
            stack.append((e['from'], trail + [e['from']]))
    out.sort()
    return out, trunc


# -------------------------------------------------------------------- facts

def load_facts(path):
    d = read_explicit(path)
    parents = d.get('parents')
    if not isinstance(parents, dict):
        raise ToolError(5, 'registry facts: missing parents object')
    for name, info in parents.items():
        if not isinstance(info, dict) or not isinstance(info.get('latest_dependencies'), dict):
            raise ToolError(5, 'registry facts: bad entry for a parent')
        if not isinstance(info.get('latest'), str) or not VER_RE.match(info['latest']):
            raise ToolError(5, 'registry facts: bad latest version for a parent')
    return d


# ------------------------------------------------------------------ decision

def decide(pkg, patched, severity, cls, parents, facts):
    stm = []
    if not parents:
        stm.append(st('fact', 'No dependents were found in the lockfile graph for this instance.'))
        return 'indeterminate', stm, None
    blocking = [p for p in parents if p['state'] is False]
    unknown = [p for p in parents if p['state'] is None]
    if unknown:
        stm.append(st('assumption', 'Some parent ranges are not plain semver (git, alias or workspace specs); they were not evaluated.'))
    if not blocking:
        if unknown:
            return 'indeterminate', stm, None
        stm.append(st('assumption', 'A published release of ' + pkg + ' at or above ' + patched + ' inside every parent range exists; this was not checked against the registry.'))
        sug = {'type': 'command', 'command': 'npm update ' + pkg, 'note': 'Suggestion only; review the lockfile diff. This tool never executes it.'}
        return 'refresh', stm, sug
    nd = [p for p in blocking if not p['direct']]
    if not nd:
        stm.append(st('fact', 'The root package.json requires ' + pkg + ' with a range that excludes ' + patched + '.'))
        sug = {'type': 'manual', 'text': 'Raise the direct ' + pkg + ' range in package.json to include ' + patched + '.'}
        return 'upgrade-direct', stm, sug
    if facts:
        results = []
        for p in nd:
            info = facts['parents'].get(p['name'])
            rng = info['latest_dependencies'].get(pkg) if info else None
            if info is None:
                stm.append(st('assumption', 'No registry facts supplied for ' + p['name'] + '; its newer releases were not evaluated.'))
                results.append(None)
                continue
            res = satisfies(patched, rng) if isinstance(rng, str) else False
            results.append(res)
            shown = safe_range(rng) if isinstance(rng, str) else '<not declared>'
            stm.append(st('fact', 'Per the supplied registry facts, the latest ' + p['name'] + ' (' + safe_ver(info['latest']) + ') declares ' + pkg + ' ' + shown + '.'))
        if results and all(r is True for r in results):
            sug = {'type': 'manual', 'text': 'Upgrade ' + ', '.join(sorted(set(p['name'] for p in nd))) + ' to the latest release, then refresh the lockfile.'}
            return 'upgrade-parent', stm, sug
    else:
        stm.append(st('assumption', 'Newer releases of the blocking parents were not checked (no registry facts supplied).'))
    if cls == 'dev' and severity == 'low':
        stm.append(st('fact', 'The instance is reachable only through devDependencies and the supplied severity is low.'))
        return 'wait', stm, {'type': 'manual', 'text': 'Wait for the parent to widen its range; re-run when a new parent release exists.'}
    for p in nd:
        stm.append(st('forecast', 'Forcing ' + pkg + ' ' + patched + ' under ' + p['name'] + ' (declares ' + p['range'] + ') may break ' + p['name'] + '; run install and the test suite after applying.'))
    sug = {'type': 'package.json-overrides', 'snippet': {'overrides': {pkg: patched}}, 'note': 'Suggestion only; npm lockfiles do not record overrides, so verify the resolved version after install.'}
    return 'override', stm, sug


def analyze(lock, package, vulnerable, patched, severity, facts):
    deadline = time.monotonic() + TIME_LIMIT
    nodes, incoming, outgoing = build_graph(lock)
    runtime = _reach(outgoing, True)
    anyset = _reach(outgoing, False)
    items = []
    for path in sorted(nodes):
        n = nodes[path]
        if path == '' or n['name'] != package:
            continue
        if satisfies(n['version'], vulnerable) is not True:
            continue
        cls = 'runtime' if path in runtime else ('dev' if path in anyset else 'unreachable')
        parents = []
        has_peer = False
        for e in incoming.get(path, []):
            frm = nodes[e['from']]
            has_peer = has_peer or e['kind'] == 'peerDependencies'
            parents.append({'name': '<root>' if e['from'] == '' else safe_name(frm['name']), 'version': safe_ver(frm['version']) if e['from'] != '' else '', 'range': safe_range(e['range']), 'direct': e['from'] == '', 'kind': e['kind'], 'state': satisfies(patched, e['range'])})
        stm = [st('fact', 'Installed ' + package + '@' + safe_ver(n['version']) + ' at ' + safe_path(path) + ' matches the vulnerable range ' + safe_range(vulnerable) + '.')]
        label = {'runtime': 'reachable through runtime dependencies', 'dev': 'reachable only through devDependencies', 'unreachable': 'not reachable from the root manifest'}[cls]
        stm.append(st('fact', 'This instance is ' + label + ' (computed from the dependency graph, not from lockfile dev flags).'))
        if has_peer:
            stm.append(st('assumption', 'Peer dependency edges were treated as inheriting the class of the declaring parent.'))
        for p in parents:
            where = 'The root manifest' if p['direct'] else p['name'] + '@' + p['version']
            word = {True: 'inside', False: 'outside', None: 'not comparable with'}[p['state']]
            stm.append(st('fact', where + ' requires ' + package + ' ' + p['range'] + '; patched ' + patched + ' is ' + word + ' that range.'))
        decision, more, sug = decide(package, patched, severity, cls, parents, facts)
        stm.extend(more)
        paths, trunc = enum_paths(nodes, incoming, path, deadline)
        if trunc:
            stm.append(st('assumption', 'Path enumeration was truncated; not every dependency path is listed.'))
        item = {'id': safe_path(path), 'title': package + '@' + safe_ver(n['version']) + ' at ' + safe_path(path), 'classification': cls, 'decision': decision, 'blocking_parents': [{'name': p['name'], 'version': p['version'], 'range': p['range'], 'direct': p['direct']} for p in parents if p['state'] is False], 'paths': paths, 'statements': stm}
        if sug:
            item['suggestion'] = sug
        items.append(item)
    top = [st('fact', 'Read only package-lock.json (lockfileVersion ' + str(lock.get('lockfileVersion')) + '). No network access, no commands executed, no files written.'), st('assumption', 'Reachability of the vulnerable code is not analyzed.')]
    if not items:
        top.append(st('fact', 'No installed instance of ' + package + ' matches the vulnerable range ' + safe_range(vulnerable) + '.'))
    return {'schema_version': SCHEMA_VERSION, 'command': 'analyze', 'title': 'Transitive fix plan for ' + package, 'summary': {'package': package, 'vulnerable_instances': len(items), 'decisions': sorted(set(i['decision'] for i in items))}, 'statements': top, 'items': items}


# ------------------------------------------------------------------ pr-check

def _overrides_of(m):
    simple = {}
    unchecked = 0
    pnpm = m.get('pnpm') if isinstance(m.get('pnpm'), dict) else {}
    for src in (m.get('overrides'), m.get('resolutions'), pnpm.get('overrides')):
        if not isinstance(src, dict):
            continue
        for k, v in src.items():
            if isinstance(v, str) and NAME_RE.match(k):
                simple[k] = v
            else:
                unchecked += 1
    return simple, unchecked


def _versions(nodes, name):
    return sorted(set(n['version'] for p, n in nodes.items() if p and n['name'] == name and n['version']))


def _reflect(nodes, name, spec):
    vs = _versions(nodes, name)
    if not vs:
        return 'absent', vs
    res = [satisfies(v, spec) for v in vs]
    if any(r is None for r in res):
        return 'unknown', vs
    return ('ok' if all(res) else 'bad'), vs


def _section(m, s):
    v = m.get(s)
    return v if isinstance(v, dict) else {}


def pr_check(bm, hm, bl, hl):
    bnodes = build_graph(bl)[0]
    hnodes = build_graph(hl)[0]
    findings = []

    def add(code, sev, title, stm):
        findings.append({'id': code + ':' + clean(title, 60), 'code': code, 'severity': sev, 'title': title, 'statements': stm})

    bo, bu = _overrides_of(bm)
    ho, hu = _overrides_of(hm)
    for name in sorted(bo):
        if name in ho:
            continue
        state, vs = _reflect(hnodes, name, bo[name])
        sn = safe_name(name)
        vtxt = ', '.join(safe_ver(v) for v in vs)
        if state == 'bad':
            add('override-dropped', 'high', 'Override for ' + sn + ' was dropped', [st('fact', 'Base package.json overrides ' + sn + ' to ' + safe_range(bo[name]) + '; head package.json has no such override.'), st('fact', 'Head lockfile resolves ' + sn + ' to ' + vtxt + ', which does not satisfy the old override spec.')])
        elif state == 'ok':
            add('override-removed-still-satisfied', 'info', 'Override for ' + sn + ' was removed but is not needed', [st('fact', 'Head lockfile resolves ' + sn + ' to ' + vtxt + ', which still satisfies the old override spec ' + safe_range(bo[name]) + '.')])
        elif state == 'absent':
            add('override-removed-package-gone', 'info', 'Override for ' + sn + ' was removed; package no longer installed', [st('fact', sn + ' does not appear in the head lockfile.')])
        else:
            add('override-removed-unverifiable', 'medium', 'Override for ' + sn + ' was removed and cannot be verified', [st('assumption', 'The old override spec is not plain semver, so the head resolution could not be compared.')])
    for name in sorted(ho):
        state, vs = _reflect(hnodes, name, ho[name])
        if state == 'bad':
            sn = safe_name(name)
            add('override-not-reflected', 'high', 'Override for ' + sn + ' is not reflected in the lockfile', [st('fact', 'Head package.json overrides ' + sn + ' to ' + safe_range(ho[name]) + ' but the head lockfile resolves ' + ', '.join(safe_ver(v) for v in vs) + '.')])
    for section in SECTIONS:
        m = _section(hm, section)
        lroot = _section(hl['packages'][''], section)
        for name in sorted(set(m) | set(lroot)):
            if m.get(name) != lroot.get(name):
                sn = safe_name(name)
                mv = safe_range(m.get(name)) if name in m else '<absent>'
                lv = safe_range(lroot.get(name)) if name in lroot else '<absent>'
                add('manifest-lock-desync', 'high', sn + ' differs between package.json and the lockfile root', [st('fact', 'Head package.json (' + section + ') declares ' + sn + ' as ' + mv + '; the head lockfile root records ' + lv + '.')])
                continue
            node = hnodes.get('node_modules/' + name)
            if node and satisfies(node['version'], m[name]) is False:
                add('resolved-out-of-range', 'medium', safe_name(name) + ' resolves outside its manifest range', [st('fact', 'Head lockfile resolves ' + safe_name(name) + ' to ' + safe_ver(node['version']) + ', outside the manifest range ' + safe_range(m[name]) + '.')])
    for section in SECTIONS:
        m = _section(hm, section)
        b = _section(bm, section)
        for name in sorted(m):
            if b.get(name) != m[name]:
                continue
            bn = bnodes.get('node_modules/' + name)
            hn = hnodes.get('node_modules/' + name)
            if bn and hn and bn['version'] and hn['version'] and bn['version'] != hn['version'] and satisfies(hn['version'], m[name]) is True:
                add('lockfile-refresh-in-range', 'info', safe_name(name) + ' refreshed inside its range', [st('fact', safe_name(name) + ' moved from ' + safe_ver(bn['version']) + ' to ' + safe_ver(hn['version']) + ' with an unchanged manifest range ' + safe_range(m[name]) + '; this is a normal lockfile refresh, not a desync.')])
    top = [st('fact', 'Compared base and head package.json (dependencies, devDependencies, optionalDependencies, overrides, resolutions, pnpm.overrides) against the base and head package-lock.json.'), st('assumption', 'npm lockfiles do not record overrides; an override counts as reflected when the resolved versions satisfy its spec.')]
    if bu or hu:
        top.append(st('assumption', 'Nested override objects and selector keys were not checked (base: ' + str(bu) + ', head: ' + str(hu) + ').'))
    bad = [f for f in findings if f['severity'] in ('high', 'medium')]
    return {'schema_version': SCHEMA_VERSION, 'command': 'pr-check', 'title': 'Dependency PR check', 'summary': {'status': 'issues' if bad else 'clean', 'high': len([f for f in findings if f['severity'] == 'high']), 'medium': len([f for f in findings if f['severity'] == 'medium']), 'info': len([f for f in findings if f['severity'] == 'info'])}, 'statements': top, 'items': findings}


# -------------------------------------------------------------------- output

def validate_report(report):
    groups = [report.get('statements', [])] + [i.get('statements', []) for i in report.get('items', [])]
    for g in groups:
        for s in g:
            if not isinstance(s, dict) or s.get('kind') not in KINDS or not isinstance(s.get('text'), str):
                raise ValueError('untyped or malformed statement')


def _group(statements, lines):
    for kind, label in (('fact', 'Facts'), ('assumption', 'Assumptions'), ('forecast', 'Forecasts')):
        sel = [s for s in statements if s['kind'] == kind]
        if sel:
            lines.append('**' + label + '**')
            lines.extend('- ' + s['text'] for s in sel)
            lines.append('')


def render_md(report):
    lines = ['# ' + clean(report['title']), '']
    _group(report['statements'], lines)
    for it in report['items']:
        lines.append('## ' + clean(it['title']))
        if 'decision' in it:
            lines.append('Decision: **' + it['decision'] + '** (' + it['classification'] + ')')
        else:
            lines.append('Severity: **' + it['severity'] + '** (' + it['code'] + ')')
        lines.append('')
        _group(it['statements'], lines)
        sug = it.get('suggestion')
        if sug:
            lines.append('Suggestion (not executed): ' + clean(json.dumps(sug, sort_keys=True), 500))
            lines.append('')
    return '\n'.join(lines)


# ----------------------------------------------------------------------- CLI

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ToolError(5, message)


def _build_parser():
    ap = _Parser(prog='tfp', description='Plan fixes for stuck transitive dependency alerts (offline, read-only).')
    sub = ap.add_subparsers(dest='cmd')
    a = sub.add_parser('analyze')
    a.add_argument('--repo', required=True)
    a.add_argument('--package', required=True)
    a.add_argument('--vulnerable', required=True)
    a.add_argument('--patched', required=True)
    a.add_argument('--severity')
    a.add_argument('--registry-facts')
    a.add_argument('--format', choices=('json', 'md'), default='json')
    p = sub.add_parser('pr-check')
    for flag in ('--base-manifest', '--head-manifest', '--base-lock', '--head-lock'):
        p.add_argument(flag, required=True)
    p.add_argument('--format', choices=('json', 'md'), default='json')
    p.add_argument('--fail-on-findings', action='store_true')
    return ap


def _cmd_analyze(args):
    if not NAME_RE.match(args.package):
        raise ToolError(5, 'invalid package name')
    if not VER_RE.match(args.patched):
        raise ToolError(5, 'invalid patched version')
    if not valid_range(args.vulnerable):
        raise ToolError(5, 'invalid or non-semver vulnerable range')
    sev = None
    if args.severity:
        sev = args.severity.lower()
        if sev not in SEVERITIES:
            raise ToolError(5, 'invalid severity')
    facts = load_facts(args.registry_facts) if args.registry_facts else None
    repo = os.path.realpath(args.repo)
    if not os.path.isdir(repo):
        raise ToolError(5, 'repo is not a directory')
    lockpath = os.path.join(repo, 'package-lock.json')
    others = [n for n in OTHER_LOCKS if os.path.lexists(os.path.join(repo, n))]
    has = os.path.lexists(lockpath)
    if has and others:
        raise ToolError(3, 'multiple lockfiles found: ' + ', '.join(['package-lock.json'] + others))
    if not has and others:
        raise ToolError(4, 'unsupported lockfile: ' + ', '.join(others) + ' (only package-lock.json v2/v3 is supported)')
    if not has:
        raise ToolError(2, 'no package-lock.json found')
    lock = read_json(lockpath, repo)
    return analyze(lock, args.package, args.vulnerable, args.patched, sev, facts)


def _cmd_pr(args):
    bm = read_explicit(args.base_manifest)
    hm = read_explicit(args.head_manifest)
    bl = read_explicit(args.base_lock)
    hl = read_explicit(args.head_lock)
    return pr_check(bm, hm, bl, hl)


def main(argv=None):
    try:
        args = _build_parser().parse_args(argv)
        if args.cmd == 'analyze':
            report = _cmd_analyze(args)
        elif args.cmd == 'pr-check':
            report = _cmd_pr(args)
        else:
            raise ToolError(5, 'a subcommand is required: analyze or pr-check')
        validate_report(report)
    except ToolError as err:
        sys.stderr.write(json.dumps({'error': err.message, 'code': err.code}) + '\n')
        return err.code
    if args.format == 'md':
        print(render_md(report))
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    if args.cmd == 'pr-check' and args.fail_on_findings and report['summary']['status'] == 'issues':
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
