"""Synthetic protocol fixtures only: these scores do not represent model review.

Used by legacy storage/readback tests to satisfy the new prerequisite contract so
those tests continue exercising their original business-state invariants. No
production gate is mocked or disabled; real semantic review lives outside tests.
"""
import copy
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location('legacy_test_harness', Path(__file__).resolve().parents[1] / 'scripts/query_harness.py')
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)


def bundle(root, project, rows, stage, revision, dataset_review_id=None):
    root = Path(root) / ('harness-fixture-' + stage + '-' + str(revision))
    root.mkdir(parents=True, exist_ok=True)
    tids = ['fixture-structure-' + str(i) for i in range(min(5, len(rows)))]
    cases = copy.deepcopy(rows)
    for case in cases:
        case.update(task_contract={'goal': 'Synthetic protocol fixture; not semantic scoring'}, eligible_templates=tids)
    dependencies = {'project_context': h.project_context(project), 'files': []}
    if stage == 'dataset':
        dependencies['dataset_review_id'] = dataset_review_id
    snapshot = h.freeze({'schema_version': 1, 'project_id': project['project_key'], 'mode': 'explicit',
                         'stage': stage, 'purpose': 'delivery', 'version': 'fixture-' + str(revision),
                         'rule_version': h.RULE_VERSION, 'producer_id': 'synthetic-contract-fixture-generator',
                         'cases': cases, 'dependencies': dependencies,
                         'catalog': {'templates': [{'id': tid, 'definition': 'Synthetic test structure ' + tid} for tid in tids]},
                         'retained_ids': []})
    header = {key: snapshot[key] for key in ('project_id', 'version', 'rule_version', 'input_hash')}
    ids = [r['id'] for r in rows]
    item = dict(header, role='item', reviewer_id='synthetic-item-fixture', covered_ids=ids, issues=[],
                items=[{'id': row['id'], 'scores': {axis: 2 for axis in h.AXES},
                        'evidence': {axis: 'Synthetic fixture for contract validation; no semantic judgment' for axis in h.AXES},
                        'protections_ok': True, 'unresolved': []} for row in rows])
    group = dict(header, role='set', reviewer_id='synthetic-set-fixture', covered_ids=ids, issues=[],
                 dimensions={g: {'score': 'N/A' if g == 'G6' or (g == 'G8' and not any(r['dimension'] == 'depth' for r in rows)) else 2,
                                 'evidence': 'Synthetic test evidence, not a real set review', 'ids': [ids[0]]} for g in h.GROUPS},
                 actual_templates={rid: tids[i % len(tids)] for i, rid in enumerate(ids)})
    result = {}
    for key, value in [('snapshot', snapshot), ('item_report', item), ('set_report', group)]:
        result[key] = str(root / (key + '.json'))
        h.write(result[key], value)
    h.write(root / 'bundle.json', result)
    return result


def showcase_rows(project):
    """Ten legally mapped examples; the legacy tests retain only q1 for N=3."""
    cases = []
    plan = project['bmk_plan']
    abilities = plan['abilities']
    for i, dimension in enumerate(['breadth'] * 4 + ['thickness'] * 3 + ['depth'] * 3):
        eligible = [a for a in abilities if a['dimensions'].get(dimension, 0)] or abilities
        ability = eligible[0]
        cases.append({'id': 'q1' if i == 0 else 'showcase-fixture-' + str(i),
                      'query': '测试任务 q1' if i == 0 else 'Showcase 协议测试 ' + str(i),
                      'dimension': dimension, 'ability_ids': [ability['id']],
                      'task_scenarios': [{'ability_id': ability['id'], 'task_scenario_id': ability['task_scenarios'][0]['id']}],
                      'user_scenario_id': plan['user_scenarios'][0]['id'], 'preconditions': '',
                      'rubrics': ['返回正确结果', '保留指定内容']})
    return cases
