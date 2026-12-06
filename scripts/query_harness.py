#!/usr/bin/env python3
"""Freeze Query candidates and validate independent semantic reviews; no model scoring or generation.

Reports are review attestations, not cryptographic proof of reviewer independence.
This tool validates their consistency and computes gates; agents supply the judgments.
"""
import argparse
import copy
import hashlib
import json
import math
import string
import sys
import unicodedata
from collections import Counter, deque
from fractions import Fraction
from pathlib import Path

RULE_VERSION = 'query-harness-v2.1'
AXES = ('context', 'user_voice', 'load', 'fit')
GROUPS = tuple('G' + str(i) for i in range(1, 9))
ROW_FIELDS = ('id', 'query', 'dimension', 'ability_ids', 'task_scenarios', 'user_scenario_id', 'preconditions', 'rubrics')
QUOTE_MARKS = frozenset("\"'《》〈〉「」『』〝〞〟‚„⹂❛❜❝❞❮❯❟❠🙶🙷🙸`")
DEFAULT_VIEW_BYTES = 24 * 1024
MAX_VIEW_LIMIT = 20


def require(ok, message):
    if not ok:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_query_punctuation(query, cid):
    """Inspect the user's words only. Preserve necessary punctuation and lexical apostrophes."""
    for pos, mark in enumerate(query):
        normalized = unicodedata.normalize('NFKC', mark)
        if normalized in ("'", '’') and 0 < pos < len(query) - 1:
            if query[pos - 1] in string.ascii_letters and query[pos + 1] in string.ascii_letters:
                continue
        if unicodedata.category(mark) in ('Pi', 'Pf') or normalized in QUOTE_MARKS:
            raise ValueError(f'{cid} 第 1 轮 Query 第 {pos + 1} 个字符 {mark} 是书名号或引号，请改用自然说法')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def project_context(project):
    return digest({key: project.get(key) for key in ('project_key', 'source_document', 'evaluation_scope',
        'scope_basis', 'shared_boundaries', 'explicit_exclusions', 'user_scenarios', 'bmk_plan',
        'snapshot_digest', 'confirmed_range_digest', 'confirmed_range', 'range_confirmation')})


def dependency_files(data, base=None, frozen=False):
    """Only explicitly typed dependencies are files; arbitrary strings are not guessed."""
    deps = data['dependencies']
    if data['purpose'] == 'delivery':
        require('files' in deps, 'Production dependencies.files must explicitly list local evidence/material files (or [] when none)')
    entries = deps.get('files', [])
    require(isinstance(entries, list), 'dependencies.files must be an array')
    canonical, seen = [], set()
    for entry in entries:
        require(isinstance(entry, dict) and text(entry.get('path')), 'Dependency file needs an actual path')
        path = Path(entry['path']).expanduser()
        if frozen:
            require(path.is_absolute() and text(entry.get('sha256')), 'Frozen dependency needs absolute path and computed sha256')
        path = (Path(base or Path.cwd()) / path).resolve() if not path.is_absolute() else path.resolve()
        require(path.is_file(), 'Dependency file missing: ' + str(path))
        require(str(path) not in seen, 'Duplicate dependency file: ' + str(path))
        seen.add(str(path))
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        require('sha256' not in entry or entry['sha256'] == actual, 'Dependency file changed: ' + str(path))
        canonical.append({**entry, 'path': str(path), 'sha256': actual})
    return canonical


def validate_row_labels(rows, plan):
    """Check confirmed labels and parentage without imposing full-set quotas on Showcase."""
    require(isinstance(plan, dict) and isinstance(plan.get('abilities'), list) and isinstance(plan.get('user_scenarios'), list), 'Current confirmed BMK labels required')
    abilities = {a['id']: {t['id'] for t in a['task_scenarios']} for a in plan['abilities']}
    users = {u['id'] for u in plan['user_scenarios']}
    for row in rows:
        cid = row['id']
        aids = row['ability_ids']
        require(isinstance(aids, list) and aids and all(isinstance(a, str) and a in abilities for a in aids), 'Ability label outside confirmed BMK: ' + cid)
        require(len(aids) == len(set(aids)), 'Duplicate ability labels: ' + cid)
        require(isinstance(row['user_scenario_id'], str) and row['user_scenario_id'] in users, 'User scenario outside confirmed BMK: ' + cid)
        tasks = row['task_scenarios']
        require(isinstance(tasks, list) and tasks, 'Task scenario labels required: ' + cid)
        pairs = []
        for task in tasks:
            require(isinstance(task, dict) and set(task) == {'ability_id', 'task_scenario_id'}, 'Task label requires explicit parent ability: ' + cid)
            aid, tid = task['ability_id'], task['task_scenario_id']
            require(isinstance(aid, str) and aid in aids and isinstance(tid, str) and tid in abilities[aid], 'Task label outside its confirmed parent ability: ' + cid)
            pairs.append((aid, tid))
        require(len(pairs) == len(set(pairs)), 'Duplicate task labels: ' + cid)
        require(pairs[0][0] == aids[0], 'Primary task must belong to primary ability: ' + cid)


def bounds(n, k):
    require(n > 0 and k > 0, 'Positive case and template counts required')
    base = Fraction(1, k)
    return math.ceil(max(0, base - Fraction(1, 10)) * n), math.floor(min(1, base + Fraction(1, 10)) * n)


def allocation_feasible(cases, template_ids, low, high):
    """Lower-bound circulation: one compatible template per case, L..U per template."""
    graph, balance = {}, Counter()
    def edge(a, b, capacity):
        graph.setdefault(a, {})[b] = graph.setdefault(a, {}).get(b, 0) + capacity
        graph.setdefault(b, {}).setdefault(a, 0)
    def bounded(a, b, lo, hi):
        edge(a, b, hi - lo)
        balance[a] -= lo
        balance[b] += lo
    for c in cases:
        node = 'case:' + c['id']
        bounded('s', node, 1, 1)
        for tid in c['eligible_templates']:
            bounded(node, 'template:' + tid, 0, 1)
    for tid in template_ids:
        bounded('template:' + tid, 't', low, high)
    bounded('t', 's', 0, len(cases))
    total = 0
    for node, amount in list(balance.items()):
        if amount > 0:
            edge('ss', node, amount)
            total += amount
        elif amount < 0:
            edge(node, 'tt', -amount)
    flow = 0
    while True:
        parents = {'ss': None}
        queue = deque(['ss'])
        while queue and 'tt' not in parents:
            node = queue.popleft()
            for other, cap in graph.get(node, {}).items():
                if cap > 0 and other not in parents:
                    parents[other] = node
                    queue.append(other)
        if 'tt' not in parents:
            break
        node, amount = 'tt', total + 1
        while parents[node] is not None:
            amount = min(amount, graph[parents[node]][node])
            node = parents[node]
        node = 'tt'
        while parents[node] is not None:
            prev = parents[node]
            graph[prev][node] -= amount
            graph[node][prev] += amount
            node = prev
        flow += amount
    return flow == total


def validate_candidate(data, frozen=False):
    require(isinstance(data, dict) and data.get('schema_version') == 1, 'Candidate schema_version must be 1')
    for key in ('project_id', 'version', 'producer_id'):
        require(text(data.get(key)), 'Candidate missing ' + key)
    require(data.get('rule_version') == RULE_VERSION, 'Unsupported rule_version')
    require(data.get('mode') in ('explicit', 'implicit'), 'Unknown mode')
    require(data.get('stage') in ('showcase', 'dataset'), 'Unknown stage')
    require(data.get('purpose') in ('historical_regression', 'delivery'), 'Unknown purpose')
    require(isinstance(data.get('dependencies'), dict) and bool(data['dependencies']), 'Task dependencies required')
    require(isinstance(data.get('catalog'), dict), 'Template catalog required')
    require(not data['catalog'].get('strata'), 'A single global template catalog is supported; stratified quotas need a validated implementation')
    templates = data['catalog'].get('templates')
    require(isinstance(templates, list) and templates, 'Template definitions required before review')
    tids = []
    for template in templates:
        require(isinstance(template, dict) and text(template.get('id')) and text(template.get('definition')), 'Template needs id and definition')
        require(template['id'] not in tids, 'Duplicate template id')
        tids.append(template['id'])
    cases = data.get('cases')
    require(isinstance(cases, list) and cases, 'Nonempty candidate cases required')
    ids = []
    for case in cases:
        require(isinstance(case, dict) and text(case.get('id')), 'Case id required')
        cid = case['id']
        require(cid not in ids, 'Duplicate case id: ' + cid)
        ids.append(cid)
        require(text(case.get('query')), 'Full current Query required: ' + cid)
        if data['mode'] == 'explicit' and data['purpose'] == 'delivery':
            validate_query_punctuation(case['query'], cid)
        require(case.get('dimension') in ('breadth', 'thickness', 'depth'), 'Invalid dimension: ' + cid)
        require(isinstance(case.get('preconditions'), str), 'Preconditions must be text: ' + cid)
        require(isinstance(case.get('rubrics'), list) and case['rubrics'] and all(text(x) for x in case['rubrics']), 'Rubrics required: ' + cid)
        require(isinstance(case.get('task_contract'), dict) and bool(case['task_contract']), 'Task protection contract required: ' + cid)
        eligible = case.get('eligible_templates')
        require(isinstance(eligible, list) and eligible and all(t in tids for t in eligible) and len(set(eligible)) == len(eligible), 'Valid eligible_templates required: ' + cid)
        if data['mode'] == 'implicit':
            require(isinstance(case.get('turns'), list) and case['turns'] and all(text(t) for t in case['turns']), 'Implicit turns required: ' + cid)
            require(isinstance(case.get('robustness'), dict), 'Implicit robustness metadata required (empty when none): ' + cid)
        elif 'turns' in case:
            require(case['turns'] == [case['query']], 'Explicit may contain only its current single turn')
    retained = data.get('retained_ids')
    require(isinstance(retained, list) and len(set(retained)) == len(retained) and set(retained) <= set(ids), 'Invalid retained_ids')
    if data['purpose'] == 'delivery' and data['stage'] == 'showcase':
        require(len(cases) == 10 and Counter(c['dimension'] for c in cases) == Counter(breadth=4, thickness=3, depth=3), 'Production Showcase requires 10 cases with 4/3/3 dimensions')
    if frozen:
        require(data.get('input_hash') == digest({k: v for k, v in data.items() if k != 'input_hash'}), 'Frozen candidate changed; freeze a new version')
        dependency_files(data, frozen=True)
    return ids, tids


def freeze(data, base=None):
    result = copy.deepcopy(data)
    require('input_hash' not in result, 'Freeze from candidate input, not an existing frozen snapshot')
    validate_candidate(result)
    files = dependency_files(result, base=base)
    if 'files' in result['dependencies'] or result['purpose'] == 'delivery':
        result['dependencies']['files'] = files
    result['input_hash'] = digest(result)
    return result


def validate_header(report, snapshot, role, ids):
    require(isinstance(report, dict), role + ' report missing')
    require(report.get('role') == role, 'Incorrect reviewer role: ' + role)
    for key in ('project_id', 'version', 'rule_version', 'input_hash'):
        require(report.get(key) == snapshot[key], role + ' report stale or mismatched: ' + key)
    require(text(report.get('reviewer_id')) and report['reviewer_id'] != snapshot['producer_id'], 'Reviewer must differ from producer')
    covered = report.get('covered_ids')
    require(isinstance(covered, list) and len(covered) == len(set(covered)) and set(covered) == set(ids), role + ' report does not cover all case ids exactly once')
    require(isinstance(report.get('issues'), list), role + ' report must explicitly include issues array')
    for issue in report['issues']:
        require(isinstance(issue, dict), 'Invalid issue')
        for key in ('id', 'evidence', 'suggestion'):
            require(text(issue.get(key)), 'Issue missing ' + key)
        allowed_criteria = set(AXES if role == 'item' else GROUPS) | {'validity'}
        require(isinstance(issue.get('criteria'), list) and issue['criteria'] and
                all(isinstance(c, str) and c in allowed_criteria for c in issue['criteria']) and
                len(issue['criteria']) == len(set(issue['criteria'])), 'Issue must name valid review criteria: ' + role)
        require(issue.get('severity') in ('must_fix', 'note'), 'Invalid issue severity')
        require(issue.get('route') in ('expression', 'task_design', 'bmk'), 'Invalid repair route')
        require(isinstance(issue.get('case_ids'), list) and issue['case_ids'] and set(issue['case_ids']) <= set(ids), 'Issue must identify affected cases')
        require(isinstance(issue.get('protected'), list) and all(text(x) for x in issue['protected']), 'Issue protected array required')


def score(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2


def evaluate(snapshot, item, group):
    ids, tids = validate_candidate(snapshot, frozen=True)
    validate_header(item, snapshot, 'item', ids)
    validate_header(group, snapshot, 'set', ids)
    require(item['reviewer_id'] != group['reviewer_id'], 'Two independent reviewer identities required')
    cases = {c['id']: c for c in snapshot['cases']}
    entries = item.get('items')
    require(isinstance(entries, list), 'Missing individual reviews')
    require(len(entries) == len(ids) and {x.get('id') for x in entries if isinstance(x, dict)} == set(ids), 'Item scores must cover each case exactly once')
    blockers, waiting, notes, grades = [], [], [], {}
    issues = [{**finding, 'review_level': role}
              for role, report in (('item', item), ('set', group)) for finding in report['issues']]
    for r in entries:
        cid = r['id']
        require(isinstance(r.get('scores'), dict) and set(r['scores']) == set(AXES) and all(score(x) for x in r['scores'].values()), 'Four integer scores in 0/1/2 required: ' + cid)
        require(isinstance(r.get('evidence'), dict) and set(r['evidence']) == set(AXES) and all(text(x) for x in r['evidence'].values()), 'Evidence for all four scores required: ' + cid)
        require(isinstance(r.get('protections_ok'), bool) and isinstance(r.get('unresolved'), list) and all(text(x) for x in r['unresolved']), 'Task/mode protection result and unresolved list required: ' + cid)
        grades[cid] = min(r['scores'].values())
        if grades[cid] == 0:
            blockers.append('Individual score is 0: ' + cid)
            for axis, value in r['scores'].items():
                if value == 0:
                    require(any(cid in issue['case_ids'] and axis in issue['criteria'] and
                                issue['severity'] == 'must_fix' for issue in item['issues']),
                            'Failing score requires actionable must_fix issue for ' + axis + ': ' + cid)
        if not r['protections_ok']:
            waiting.append('Task or mode preservation not verified: ' + cid)
        if r['unresolved']:
            waiting.extend(cid + ': ' + problem for problem in r['unresolved'])
    ones = sum(v == 1 for v in grades.values())
    if ones > len(ids) * 3 // 10:
        blockers.append('Too many 1-point cases: ' + str(ones))
    elif ones > len(ids) // 5:
        require(text(item.get('one_share_reason')), 'One-point share above 20% needs batch acceptance reason')
        notes.append('One-point share exceeds normal 20% target; accepted within 30% cap with batch reason')
    dimensions = group.get('dimensions')
    require(isinstance(dimensions, dict) and set(dimensions) == set(GROUPS), 'All eight set dimensions required')
    has_multi = snapshot['mode'] == 'implicit' and any(len(c['turns']) > 1 for c in cases.values())
    has_depth = any(c['dimension'] == 'depth' for c in cases.values())
    set_grades = {}
    for key, dim in dimensions.items():
        require(isinstance(dim, dict) and text(dim.get('evidence')), 'Set dimension evidence required: ' + key)
        require(isinstance(dim.get('ids'), list) and set(dim['ids']) <= set(ids), 'Set dimension evidence ids required: ' + key)
        na = (key == 'G6' and not has_multi) or (key == 'G8' and not has_depth)
        if na:
            require(dim.get('score') == 'N/A', 'Inapplicable dimension must be N/A: ' + key)
        else:
            require(score(dim.get('score')) and dim['ids'], 'Applicable dimension needs integer score and evidence ids: ' + key)
            set_grades[key] = dim['score']
            if dim['score'] == 0:
                blockers.append('Set dimension is 0: ' + key)
                require(any(key in issue['criteria'] and issue['severity'] == 'must_fix' for issue in group['issues']),
                        'Failing set dimension requires actionable issue for ' + key)
    actual = group.get('actual_templates')
    require(isinstance(actual, dict) and set(actual) == set(ids), 'Actual template classifications must cover all cases')
    counts = Counter()
    for cid, tid in actual.items():
        require(tid in tids, 'Actual template outside frozen catalog: ' + cid)
        if tid not in cases[cid]['eligible_templates']:
            blockers.append('Actual template incompatible with frozen case: ' + cid)
        counts[tid] += 1
    low, high = bounds(len(ids), len(tids))
    feasible = allocation_feasible(list(cases.values()), tids, low, high)
    if not feasible:
        blockers.append('Template allocation infeasible; revise catalog/compatibility before generation')
    for tid in tids:
        if not low <= counts[tid] <= high:
            blockers.append('Template outside 1/K +/-10 percentage points: ' + tid)
    blockers.extend('Unresolved must_fix: ' + issue['id'] for issue in issues if issue['severity'] == 'must_fix')
    status = 'waiting_evidence' if waiting else 'needs_revision' if blockers else 'passed'
    packet = []
    for issue in issues:
        if issue['severity'] != 'must_fix':
            continue
        packet.append({**copy.deepcopy(issue), 'input_hash': snapshot['input_hash'], 'version': snapshot['version'],
                       'cases': [copy.deepcopy(cases[cid]) for cid in issue['case_ids']]})
    for review in entries:
        if review['protections_ok'] and not review['unresolved']:
            continue
        cid = review['id']
        reasons = list(review['unresolved'])
        if not review['protections_ok']:
            reasons.insert(0, 'Task or mode preservation has not been verified')
        packet.append({'id': 'waiting-evidence:' + cid, 'status': 'waiting_evidence', 'route': 'task_design',
                       'case_ids': [cid], 'evidence': reasons,
                       'suggestion': 'Supply verifiable evidence or revise the case while preserving its task contract, then freeze and review again. Do not treat unresolved facts as a style score.',
                       'protected': ['Preserve the complete task contract and mode boundaries'],
                       'task_contracts': {cid: copy.deepcopy(cases[cid]['task_contract'])},
                       'input_hash': snapshot['input_hash'], 'version': snapshot['version'],
                       'cases': [copy.deepcopy(cases[cid])]})
    # Structural distribution failures may have no model-authored issue yet. Preserve
    # the whole frozen set and blockers rather than inventing a semantic instruction.
    if blockers and not packet:
        packet.append({'id': 'gate-diagnostics', 'route': 'expression', 'evidence': blockers,
                       'suggestion': 'Review these gate diagnostics and return evidence-based repairs; do not change business quotas.',
                       'input_hash': snapshot['input_hash'], 'version': snapshot['version'], 'cases': list(cases.values())})
    return {'schema_version': 1, 'rule_version': RULE_VERSION, 'project_id': snapshot['project_id'],
            'input_hash': snapshot['input_hash'], 'version': snapshot['version'], 'stage': snapshot['stage'],
            'purpose': snapshot['purpose'], 'status': status, 'expression_passed': status == 'passed',
            'formal_delivery_eligible': status == 'passed' and snapshot['purpose'] == 'delivery' and snapshot['mode'] == 'explicit',
            'publication_note': 'Expression gate only; existing business, BMK, material, Rubrics and remote evidence gates still apply.',
            'count': len(ids), 'case_grades': grades,
            'zero_count': sum(v == 0 for v in grades.values()), 'one_count': ones,
            'two_count': sum(v == 2 for v in grades.values()),
            'one_limits': {'normal': len(ids) // 5, 'maximum': len(ids) * 3 // 10},
            'set_grades': set_grades, 'set_grade': min(set_grades.values()),
            'template_distribution': {'counts': {t: counts[t] for t in tids}, 'lower': low, 'upper': high, 'feasible': feasible},
            'blockers': blockers, 'waiting_evidence': waiting, 'notes': notes, 'repair_packet': packet,
            'report_hashes': {'item': digest(item), 'set': digest(group)}}


def load_bundle(bundle, base=None):
    if isinstance(bundle, (str, Path)):
        file = Path(bundle).expanduser()
        file = (Path(base or Path.cwd()) / file).resolve() if not file.is_absolute() else file.resolve()
        base, bundle = file.parent, read(file)
    base = Path(base or Path.cwd())
    require(isinstance(bundle, dict), 'Harness bundle required: snapshot/item_report/set_report')
    loaded = {}
    paths = {}
    for key in ('snapshot', 'item_report', 'set_report'):
        require(text(bundle.get(key)), 'Harness bundle missing ' + key)
        path = Path(bundle[key]).expanduser()
        path = (base / path).resolve() if not path.is_absolute() else path.resolve()
        require(path.is_file(), 'Harness evidence missing: ' + str(path))
        paths[key] = str(path)
        loaded[key] = read(path)
    return paths, loaded


def enforce_delivery(bundle, project, stage, rows, base=None, dataset_review_id=None):
    paths, data = load_bundle(bundle, base)
    snap = data['snapshot']
    result = evaluate(snap, data['item_report'], data['set_report'])
    require(result['formal_delivery_eligible'], 'Query harness did not pass for formal Explicit delivery: ' + result['status'])
    require(snap['project_id'] == project['project_key'] and snap['stage'] == stage, 'Harness project/stage mismatch')
    require(snap['dependencies'].get('project_context') == project_context(project), 'Harness scope/BMK/project dependencies changed')
    if stage == 'dataset':
        require(text(dataset_review_id), 'Current confirmed dataset review id required')
        require(snap['dependencies'].get('dataset_review_id') == dataset_review_id,
                'Harness Showcase approval/chat feedback changed; review the current dataset again')
    require(isinstance(rows, list) and rows, 'Current complete rows required for harness binding')
    require(all(isinstance(row, dict) and set(ROW_FIELDS) <= set(row) for row in rows), 'Canonical current rows required for harness binding')
    require(len({row['id'] for row in rows}) == len(rows), 'Duplicate current row ids')
    validate_row_labels(rows, project.get('bmk_plan'))
    snapshot_rows = [{key: c.get(key) for key in ROW_FIELDS} for c in snap['cases']]
    expected = [{key: r[key] for key in ROW_FIELDS} for r in rows]
    require({r['id']: r for r in snapshot_rows} == {r['id']: r for r in expected}, 'Current Query/environment/Rubrics/labels differ from harness snapshot')
    return {'files': paths, 'input_hash': snap['input_hash'], 'report_hashes': result['report_hashes'], 'status': 'passed'}


def enforce_showcase(project, base=None):
    outputs = project.get('outputs') or {}
    ref = outputs.get('showcase_rows')
    require(text(ref), 'Save actual Showcase canonical rows before completion')
    path = Path(ref).expanduser()
    path = (Path(base or Path.cwd()) / path).resolve() if not path.is_absolute() else path.resolve()
    rows = read(path).get('rows')
    return enforce_delivery(outputs.get('showcase_harness'), project, 'showcase', rows, base)


def encoded_view(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + '\n'


def bounded_view(value, max_bytes=DEFAULT_VIEW_BYTES):
    require(isinstance(max_bytes, int) and 512 <= max_bytes <= DEFAULT_VIEW_BYTES,
            'max-bytes must be between 512 and 24576')
    rendered = encoded_view(value)
    size = len(rendered.encode('utf-8'))
    require(size <= max_bytes,
            'Selected view is ' + str(size) + ' bytes, above budget ' + str(max_bytes) + '; reduce --limit, select --id, or use --output to save the complete view. No content was truncated.')
    return rendered


def review_issue_entries(result, item, group):
    """One discovery index for repairs, reviewer notes and accepted boundary scores."""
    entries = []
    for index, packet in enumerate(result['repair_packet']):
        entry = {key: copy.deepcopy(value) for key, value in packet.items() if key not in ('cases', 'task_contracts')}
        entry.setdefault('case_ids', [case['id'] for case in packet.get('cases', [])])
        entries.append({**entry, 'kind': 'repair', 'ref': 'repair:' + str(index)})
    for role, report in (('item', item), ('set', group)):
        for index, issue in enumerate(report['issues']):
            if issue['severity'] == 'note':
                entries.append({**copy.deepcopy(issue), 'review_level': role, 'kind': 'note', 'ref': role + ':note:' + str(index)})
    for entry in item['items']:
        if min(entry['scores'].values()) == 1:
            entries.append({'kind': 'accepted_boundary', 'review_level': 'item', 'ref': 'item:one:' + entry['id'], 'case_ids': [entry['id']],
                            'scores': copy.deepcopy(entry['scores']), 'evidence': copy.deepcopy(entry['evidence']),
                            'acceptance_reason': entry.get('acceptance_reason', '')})
    for key, entry in group['dimensions'].items():
        if entry['score'] == 1:
            entries.append({'kind': 'accepted_boundary', 'review_level': 'set', 'ref': 'set:one:' + key, 'case_ids': list(entry['ids']),
                            'dimension': key, 'evidence': entry['evidence'], 'acceptance_reason': entry.get('acceptance_reason', '')})
    return entries


def diagnostic_counts(result, entries=None):
    counts = {key: len(result[key]) for key in ('blockers', 'waiting_evidence', 'notes', 'repair_packet')}
    counts.update(notes_scope='gate_generated_only', gate_notes=len(result['notes']),
                  review_notes=None if entries is None else sum(e['kind'] == 'note' for e in entries),
                  accepted_boundary_entries=None if entries is None else sum(e['kind'] == 'accepted_boundary' for e in entries),
                  visible_issue_count=None if entries is None else len(entries))
    return counts


def evaluation_summary(result, output_path, preview_limit=5, item=None, group=None, sources=None):
    """Bound coordinator stdout; the saved result still contains every diagnostic."""
    summary = {key: copy.deepcopy(value) for key, value in result.items()
               if key not in ('repair_packet', 'case_grades', 'blockers', 'waiting_evidence', 'notes')}
    require((item is None) == (group is None), 'Both reports are needed to count reviewer notes')
    entries = review_issue_entries(result, item, group) if item is not None else None
    counts = diagnostic_counts(result, entries)
    clipped = {}
    for key in ('blockers', 'waiting_evidence', 'notes'):
        entries = result[key]
        summary[key] = [entry if len(entry) <= 240 else entry[:240] + '…' for entry in entries[:preview_limit]]
        clipped[key] = len(entries) > preview_limit or any(len(entry) > 240 for entry in entries[:preview_limit])
    templates = summary['template_distribution']['counts']
    if len(templates) > MAX_VIEW_LIMIT:
        summary['template_distribution']['counts'] = dict(list(templates.items())[:MAX_VIEW_LIMIT])
    summary['template_distribution']['counts_omitted'] = max(0, len(templates) - MAX_VIEW_LIMIT)
    summary.update(diagnostic_counts=counts, diagnostic_preview_truncated=clipped,
                   repair_count=len(result['repair_packet']), result_file=str(Path(output_path).resolve()),
                   notes_scope='The notes field contains gate-generated hints only; reviewer notes and accepted boundary scores are counted separately.',
                   view_note='Bounded diagnostic preview only. Full repair cases are in result_file; reviewer notes remain in the original reports. Use inspect issues for the combined index.')
    if sources:
        summary['issues_read_command'] = ['python3', str(Path(__file__).resolve()), 'inspect',
                                         '--snapshot', str(Path(sources['snapshot']).resolve()),
                                         '--view', 'issues', '--item-report', str(Path(sources['item_report']).resolve()),
                                         '--set-report', str(Path(sources['set_report']).resolve()), '--offset', '0', '--limit', '5']
    return summary


def inspect_view(snapshot, view='summary', case_ids=None, offset=0, limit=5, item=None, group=None):
    """Read-only projections; full cases are never shortened and no reviews are inferred."""
    ids, tids = validate_candidate(snapshot, frozen=True)
    require(isinstance(offset, int) and offset >= 0, 'offset must be non-negative')
    require(isinstance(limit, int) and 1 <= limit <= MAX_VIEW_LIMIT, 'limit must be between 1 and 20')
    selected = case_ids or []
    require(len(selected) == len(set(selected)), 'Duplicate requested case ids')
    require(set(selected) <= set(ids), 'Unknown requested case id; inspect does not silently omit missing cases')
    require(view in ('summary', 'context', 'cases', 'issues'), 'Unknown inspect view')
    require(not selected or view in ('cases', 'issues'), '--id applies to cases or issues only')
    require((item is None) == (group is None), 'Provide both current item and set reports, or neither')
    result = evaluate(snapshot, item, group) if item is not None else None
    issue_entries = review_issue_entries(result, item, group) if result else None
    header = {key: snapshot[key] for key in ('project_id', 'version', 'rule_version', 'input_hash', 'mode', 'stage', 'purpose')}
    header.update(view=view, read_only=True,
                  review_status=result['status'] if result else 'not_loaded',
                  view_note='A view or hash is not semantic approval. Reviewers must read every case and its relevant dependencies; repairs require the complete affected cases.')
    if view == 'summary':
        data = dict(header, count=len(ids), by_dimension=dict(Counter(case['dimension'] for case in snapshot['cases'])),
                    retained_count=len(snapshot['retained_ids']), template_count=len(tids),
                    dependency_file_count=len(snapshot['dependencies'].get('files', [])),
                    available_views=['context', 'cases', 'issues'],
                    context_hint='Read context for the complete catalog, dependencies and retained ids; read cases through all pages before reviewing.')
        if result:
            data['review_summary'] = {key: result[key] for key in ('zero_count', 'one_count', 'two_count', 'one_limits', 'set_grades', 'set_grade')}
            data['diagnostic_counts'] = diagnostic_counts(result, issue_entries)
            data['issues_hint'] = 'Use the same snapshot and reports with --view issues; its matched count includes reviewer notes and accepted boundary entries, not just gate diagnostics.'
        return data
    if view == 'context':
        return {**header, 'context': copy.deepcopy({key: value for key, value in snapshot.items() if key != 'cases'})}
    if view == 'cases':
        entries = [copy.deepcopy(case) for case in snapshot['cases'] if not selected or case['id'] in selected]
    else:
        require(result is not None, 'issues view requires both current independent reports')
        entries = issue_entries
        if selected:
            entries = [entry for entry in entries if set(selected) & set(entry['case_ids'])]
        header['repair_read_hint'] = 'Before any repair, use inspect --view cases --id for every affected case_id; issue views omit duplicated cases, not requirements.'
    page = entries[offset:offset + limit]
    return {**header, 'count': len(page), 'matched': len(entries), 'offset': offset, 'limit': limit,
            'next_offset': offset + limit if offset + limit < len(entries) else None,
            'cases' if view == 'cases' else 'issues': page}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    cmd = sub.add_parser('freeze')
    cmd.add_argument('--input', required=True)
    cmd.add_argument('--output', required=True)
    cmd = sub.add_parser('evaluate')
    cmd.add_argument('--snapshot', required=True)
    cmd.add_argument('--item-report', required=True)
    cmd.add_argument('--set-report', required=True)
    cmd.add_argument('--output', required=True)
    cmd.add_argument('--max-bytes', type=int, default=DEFAULT_VIEW_BYTES)
    cmd = sub.add_parser('context')
    cmd.add_argument('--project-state', required=True)
    cmd.add_argument('--dataset-state', help='Include the current approved Showcase and chat-feedback review id')
    cmd = sub.add_parser('inspect', help='Read bounded summaries, full case pages, context or current review issues')
    cmd.add_argument('--snapshot', required=True)
    cmd.add_argument('--view', choices=('summary', 'context', 'cases', 'issues'), default='summary')
    cmd.add_argument('--id', dest='case_ids', action='append')
    cmd.add_argument('--offset', type=int, default=0)
    cmd.add_argument('--limit', type=int, default=5)
    cmd.add_argument('--item-report')
    cmd.add_argument('--set-report')
    cmd.add_argument('--max-bytes', type=int, default=DEFAULT_VIEW_BYTES)
    cmd.add_argument('--output', help='Save the complete selected view and print only its location')
    args = parser.parse_args()
    if args.command == 'freeze':
        frozen = freeze(read(args.input), base=Path(args.input).resolve().parent)
        require(not Path(args.output).exists(), 'Frozen version already exists; use a new version/path')
        write(args.output, frozen)
        print(json.dumps({'ok': True, 'input_hash': frozen['input_hash'], 'count': len(frozen['cases'])}))
    elif args.command == 'context':
        project = read(args.project_state)
        result = {'project_context': project_context(project)}
        if args.dataset_state:
            state = read(args.dataset_state)
            require(state.get('project_key') == project['project_key'], 'Dataset state belongs to another project')
            require(text(state.get('review_id')) and (state.get('confirmation') or {}).get('review_id') == state['review_id'],
                    'Current Showcase and feedback must be confirmed first')
            result['dataset_review_id'] = state['review_id']
        print(json.dumps(result))
    elif args.command == 'inspect':
        view = inspect_view(read(args.snapshot), args.view, args.case_ids, args.offset, args.limit,
                            read(args.item_report) if args.item_report else None,
                            read(args.set_report) if args.set_report else None)
        if args.output:
            # Validate budget even when the selected payload goes directly to disk.
            require(not Path(args.output).exists(), 'Inspect output already exists; choose a new path to preserve source and evidence files')
            summary = {key: view[key] for key in ('project_id', 'version', 'input_hash', 'view', 'read_only', 'review_status')}
            summary.update(output_file=str(Path(args.output).resolve()), output_bytes=len(encoded_view(view).encode('utf-8')),
                           complete_selected_view=True, view_note='Saved projection is not approval; read all required evidence before reviewing or repairing.')
            rendered = bounded_view(summary, args.max_bytes)
            write(args.output, view)
        else:
            rendered = bounded_view(view, args.max_bytes)
        print(rendered, end='')
    else:
        item, group = read(args.item_report), read(args.set_report)
        result = evaluate(read(args.snapshot), item, group)
        write(args.output, result)
        summary = evaluation_summary(result, args.output, item=item, group=group,
                                     sources={'snapshot': args.snapshot, 'item_report': args.item_report, 'set_report': args.set_report})
        print(bounded_view(summary, args.max_bytes), end='')
        return 0 if result['expression_passed'] else 2
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({'ok': False, 'status': 'waiting_evidence', 'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
