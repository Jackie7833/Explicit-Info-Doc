"""Bounded read-only harness views; synthetic scores are protocol fixtures only."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/query_harness.py'
SPEC = importlib.util.spec_from_file_location('harness_context_test', SCRIPT)
h = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(h)


def fixture():
    tids = ['A', 'B', 'C', 'D', 'E']
    cases = [{'id': 'q' + str(i), 'query': '测试查询 ' + str(i), 'dimension': 'depth' if i >= 7 else 'breadth',
              'ability_ids': ['a'], 'task_scenarios': [{'ability_id': 'a', 'task_scenario_id': 't'}],
              'user_scenario_id': 'u', 'preconditions': '需要的材料', 'rubrics': ['必要标准'],
              'task_contract': {'goal': '原任务', 'protected': ['原事实'], 'extra_evidence': {'source': '保留附加字段'}},
              'eligible_templates': tids} for i in range(10)]
    snap = h.freeze({'schema_version': 1, 'project_id': 'context-fixture', 'version': 'v1',
                     'rule_version': h.RULE_VERSION, 'producer_id': 'generator', 'mode': 'explicit',
                     'stage': 'dataset', 'purpose': 'historical_regression', 'cases': cases,
                     'dependencies': {'files': [], 'scope': {'goal': '完整范围内容'}},
                     'retained_ids': ['q0'], 'catalog': {'templates': [{'id': t, 'definition': '合法结构 ' + t} for t in tids]}})
    header = {key: snap[key] for key in ('project_id', 'version', 'rule_version', 'input_hash')}
    ids = [case['id'] for case in cases]
    item = dict(header, role='item', reviewer_id='item-reviewer', covered_ids=ids, issues=[],
                items=[{'id': cid, 'scores': {a: 2 for a in h.AXES},
                        'evidence': {a: '协议夹具，非真实语义评分' for a in h.AXES},
                        'protections_ok': True, 'unresolved': []} for cid in ids])
    group = dict(header, role='set', reviewer_id='set-reviewer', covered_ids=ids, issues=[],
                 dimensions={key: {'score': 'N/A' if key == 'G6' else 2,
                                    'evidence': '协议夹具，非真实语义评分', 'ids': [ids[0]]} for key in h.GROUPS},
                 actual_templates={cid: tids[i % len(tids)] for i, cid in enumerate(ids)})
    return snap, item, group


class HarnessContext(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='harness-context-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.snap, self.item, self.group = fixture()
        for name, value in [('snapshot', self.snap), ('item', self.item), ('set', self.group)]:
            h.write(self.root / (name + '.json'), value)

    def cli(self, *args, code=0):
        p = subprocess.run([sys.executable, '-B', str(SCRIPT), *map(str, args)], capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout if p.stdout else p.stderr), p

    def test_summary_has_no_candidate_body_and_does_not_imply_review(self):
        result = h.inspect_view(self.snap)
        self.assertEqual(result['count'], 10)
        self.assertEqual(result['review_status'], 'not_loaded')
        self.assertNotIn('expression_passed', result)
        self.assertNotIn('cases', result)
        self.assertNotIn('测试查询', json.dumps(result, ensure_ascii=False))

    def test_all_case_pages_preserve_every_field_and_cover_full_set(self):
        output = []
        offset = 0
        while True:
            result = h.inspect_view(self.snap, 'cases', offset=offset, limit=3)
            output.extend(result['cases'])
            if result['next_offset'] is None:
                break
            offset = result['next_offset']
        self.assertEqual(output, self.snap['cases'])
        self.assertEqual(len({c['id'] for c in output}), 10)

    def test_id_filter_keeps_full_task_payload_and_rejects_missing(self):
        result = h.inspect_view(self.snap, 'cases', ['q3'])
        self.assertEqual(result['cases'], [self.snap['cases'][3]])
        for ids in (['unknown'], ['q1', 'q1']):
            with self.assertRaises(ValueError):
                h.inspect_view(self.snap, 'cases', ids)

    def test_context_preserves_global_dependencies_catalog_and_retained_ids(self):
        result = h.inspect_view(self.snap, 'context')
        self.assertEqual(result['context'], {k: v for k, v in self.snap.items() if k != 'cases'})

    def test_bounds_and_unsupported_filters_rejected(self):
        for kwargs in ({'limit': 0}, {'limit': 21}, {'offset': -1}, {'view': 'summary', 'case_ids': ['q0']}):
            with self.assertRaises(ValueError):
                h.inspect_view(self.snap, **kwargs)
        with self.assertRaises(ValueError):
            h.bounded_view({'a': 1}, 100)

    def test_byte_budget_rejects_without_truncation_and_file_export_retains_full_case(self):
        candidate = copy.deepcopy(self.snap)
        candidate.pop('input_hash')
        candidate['cases'][0]['query'] = '必要事实' * 4000
        snap = h.freeze(candidate)
        source = self.root / 'large.json'
        h.write(source, snap)
        before = source.read_bytes()
        result, _ = self.cli('inspect', '--snapshot', source, '--view', 'cases', '--id', 'q0', code=1)
        self.assertIn('No content was truncated', result['error'])
        target = self.root / 'view.json'
        result, proc = self.cli('inspect', '--snapshot', source, '--view', 'cases', '--id', 'q0', '--output', target)
        self.assertTrue(result['complete_selected_view'])
        self.assertLess(len(proc.stdout.encode()), h.DEFAULT_VIEW_BYTES)
        self.assertEqual(h.read(target)['cases'], [snap['cases'][0]])
        self.assertEqual(source.read_bytes(), before)

    def test_inspect_cannot_overwrite_snapshot_or_report(self):
        for name in ('snapshot', 'item'):
            path = self.root / (name + '.json')
            original = path.read_bytes()
            self.cli('inspect', '--snapshot', self.root / 'snapshot.json', '--output', path, code=1)
            self.assertEqual(path.read_bytes(), original)

    def test_stale_snapshot_or_one_stale_report_is_rejected(self):
        self.item['input_hash'] = 'old-version'
        with self.assertRaises(ValueError):
            h.inspect_view(self.snap, 'issues', item=self.item, group=self.group)
        with self.assertRaises(ValueError):
            h.inspect_view(self.snap, item=self.item)
        self.snap['cases'][0]['query'] += '变化'
        with self.assertRaises(ValueError):
            h.inspect_view(self.snap)

    def test_issues_require_reports_and_retain_actionable_evidence_without_case_duplication(self):
        with self.assertRaises(ValueError):
            h.inspect_view(self.snap, 'issues')
        self.item['items'][0]['scores']['load'] = 0
        self.item['issues'] = [{'id': 'i1', 'case_ids': ['q0'], 'severity': 'must_fix', 'criteria': ['load'], 'evidence': '完整问题证据',
                                'suggestion': '具体改法', 'route': 'expression', 'protected': ['原事实']}]
        result = h.inspect_view(self.snap, 'issues', ['q0'], item=self.item, group=self.group)
        self.assertEqual(result['review_status'], 'needs_revision')
        issue = result['issues'][0]
        self.assertEqual(issue['evidence'], '完整问题证据')
        self.assertEqual(issue['protected'], ['原事实'])
        self.assertNotIn('cases', issue)
        full = h.evaluate(self.snap, self.item, self.group)
        self.assertEqual(full['repair_packet'][0]['cases'], [self.snap['cases'][0]])

    def test_optional_notes_and_accepted_boundary_remain_discoverable(self):
        self.item['items'][0]['scores']['load'] = 1
        self.item['items'][0]['acceptance_reason'] = '少量边界可保留'
        self.item['issues'] = [{'id': 'n1', 'case_ids': ['q0'], 'severity': 'note', 'criteria': ['load'], 'evidence': '可选精简点',
                                'suggestion': '局部精简', 'route': 'expression', 'protected': ['原事实']}]
        self.group['dimensions']['G3'].update(score=1, acceptance_reason='小样本业务依据')
        view = h.inspect_view(self.snap, 'issues', item=self.item, group=self.group)
        self.assertEqual([e['kind'] for e in view['issues']], ['note', 'accepted_boundary', 'accepted_boundary'])
        summary = h.inspect_view(self.snap, item=self.item, group=self.group)
        self.assertEqual(summary['diagnostic_counts']['gate_notes'], 0)
        self.assertEqual(summary['diagnostic_counts']['review_notes'], 1)
        self.assertEqual(summary['diagnostic_counts']['accepted_boundary_entries'], 2)
        self.assertEqual(summary['diagnostic_counts']['visible_issue_count'], view['matched'])

    def test_note_only_pass_still_exposes_note_count_and_inspection_route(self):
        self.group['issues'] = [{'id': 'historical-limit', 'case_ids': ['q0'], 'severity': 'note', 'criteria': ['validity'],
                                 'evidence': '历史事实未重新执行', 'suggestion': '正式交付前核验',
                                 'route': 'task_design', 'protected': ['实际业务条件']}]
        expected_result = h.evaluate(self.snap, self.item, self.group)
        self.assertEqual(expected_result['notes'], [])
        summary = h.inspect_view(self.snap, item=self.item, group=self.group)
        self.assertEqual(summary['review_status'], 'passed')
        self.assertEqual(summary['diagnostic_counts']['gate_notes'], 0)
        self.assertEqual(summary['diagnostic_counts']['review_notes'], 1)
        self.assertEqual(summary['diagnostic_counts']['visible_issue_count'], 1)
        self.assertIn('--view issues', summary['issues_hint'])
        h.write(self.root / 'set.json', self.group)
        target = self.root / 'note-result.json'
        result, _ = self.cli('evaluate', '--snapshot', self.root / 'snapshot.json', '--item-report', self.root / 'item.json',
                             '--set-report', self.root / 'set.json', '--output', target)
        self.assertEqual(result['notes'], [])  # Existing gate-only output remains compatible.
        self.assertEqual(result['diagnostic_counts']['review_notes'], 1)
        self.assertEqual(result['diagnostic_counts']['visible_issue_count'], 1)
        self.assertIn('issues', result['issues_read_command'])
        other_cwd = self.root / 'unrelated-working-directory'
        other_cwd.mkdir()
        reopened = subprocess.run(result['issues_read_command'], cwd=other_cwd, capture_output=True, text=True)
        self.assertEqual(reopened.returncode, 0, reopened.stdout + reopened.stderr)
        self.assertEqual(json.loads(reopened.stdout)['issues'][0]['id'], 'historical-limit')
        self.assertEqual(h.read(target), expected_result)

    def test_summary_issue_count_matches_all_issue_pages(self):
        self.item['issues'] = [{'id': 'n' + str(i), 'case_ids': ['q' + str(i % 10)], 'severity': 'note', 'criteria': ['validity'],
                                'evidence': '真实备注 ' + str(i), 'suggestion': '按需核实',
                                'route': 'task_design', 'protected': ['原任务']} for i in range(17)]
        summary = h.inspect_view(self.snap, item=self.item, group=self.group)
        seen, offset = [], 0
        while True:
            page = h.inspect_view(self.snap, 'issues', offset=offset, limit=5, item=self.item, group=self.group)
            seen.extend(page['issues'])
            if page['next_offset'] is None:
                break
            offset = page['next_offset']
        self.assertEqual(summary['diagnostic_counts']['review_notes'], 17)
        self.assertEqual(summary['diagnostic_counts']['visible_issue_count'], len(seen))
        self.assertEqual(len({e['ref'] for e in seen}), 17)

    def test_evaluate_stdout_bounded_but_full_diagnostics_saved(self):
        self.item['items'][0]['unresolved'] = ['需要核实的事实' * 80 + str(i) for i in range(30)]
        h.write(self.root / 'item.json', self.item)
        target = self.root / 'result.json'
        result, proc = self.cli('evaluate', '--snapshot', self.root / 'snapshot.json', '--item-report', self.root / 'item.json',
                                '--set-report', self.root / 'set.json', '--output', target, code=2)
        self.assertEqual(result['status'], 'waiting_evidence')
        self.assertEqual(result['diagnostic_counts']['waiting_evidence'], 30)
        self.assertEqual(len(result['waiting_evidence']), 5)
        self.assertTrue(result['diagnostic_preview_truncated']['waiting_evidence'])
        self.assertLess(len(proc.stdout.encode()), h.DEFAULT_VIEW_BYTES)
        full = h.read(target)
        self.assertEqual(len(full['waiting_evidence']), 30)
        self.assertEqual(full['repair_packet'][0]['cases'], [self.snap['cases'][0]])

    def test_inspection_does_not_modify_inputs(self):
        paths = [self.root / (name + '.json') for name in ('snapshot', 'item', 'set')]
        before = [p.read_bytes() for p in paths]
        self.cli('inspect', '--snapshot', paths[0], '--view', 'issues', '--item-report', paths[1], '--set-report', paths[2])
        self.assertEqual([p.read_bytes() for p in paths], before)


if __name__ == '__main__':
    unittest.main()
