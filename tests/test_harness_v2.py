"""Synthetic gate regressions; these fixtures are not semantic review evidence."""
import copy
import unittest

from test_harness_context import fixture, h


def issue(role, criteria, ids=None, severity='must_fix'):
    return {'id': role + '-finding', 'case_ids': ids or ['q0'], 'criteria': criteria,
            'severity': severity, 'evidence': '定位到的协议测试问题',
            'suggestion': '根据事实修订并重审', 'route': 'expression', 'protected': ['任务原意']}


def refreeze(snapshot, item, group):
    candidate = copy.deepcopy(snapshot)
    candidate.pop('input_hash')
    frozen = h.freeze(candidate)
    for report in (item, group):
        report.update({key: frozen[key] for key in ('project_id', 'version', 'rule_version', 'input_hash')})
    return frozen


class HarnessV2(unittest.TestCase):
    def setUp(self):
        self.snap, self.item, self.group = fixture()

    def evaluate(self):
        return h.evaluate(self.snap, self.item, self.group)

    def set_ones(self, count):
        for entry in self.item['items'][:count]:
            entry['scores']['load'] = 1
            entry['evidence']['load'] = '轻微重复，可接受保留，无需尝试精简换取通过'

    def production_candidate(self, stage):
        candidate = copy.deepcopy(self.snap)
        candidate.pop('input_hash')
        candidate.update(stage=stage, purpose='delivery')
        for row in candidate['cases'][4:7]:
            row['dimension'] = 'thickness'
        return candidate

    def test_formal_stages_reject_quoted_user_text_including_retained_cases(self):
        for stage in ('showcase', 'dataset'):
            candidate = self.production_candidate(stage)
            for mark in "'\"《》〈〉“”‘’「」『』＂＇«»‹›﹁﹂︽︾｢｣〝〞〟„‚⹂❝❞`｀":
                with self.subTest(stage=stage, mark=mark):
                    candidate['cases'][0]['query'] = '我想找' + mark + '动画片'
                    with self.assertRaisesRegex(ValueError, 'q0 第 1 轮 Query 第 4 个字符'):
                        h.freeze(candidate)

    def test_punctuation_scope_preserves_words_materials_and_grading(self):
        candidate = self.production_candidate('showcase')
        case = candidate['cases'][0]
        case.update(query="我发的清单里，O’Connor 的 Don't Stop 有几个版本？看下，回头发我。",
                    preconditions='附件原文含「曲名」和《唱片目录》。',
                    rubrics=['依据附件的“曲名”字段核对数量。'])
        candidate['cases'][1]['id'] = '管理编号「2」'
        self.assertEqual(h.freeze(candidate)['cases'], candidate['cases'])

    def test_v2_freeze_requires_new_semantic_review(self):
        candidate = self.production_candidate('dataset')
        candidate['rule_version'] = 'query-harness-v2'
        with self.assertRaisesRegex(ValueError, 'Unsupported rule_version'):
            h.freeze(candidate)

    def test_dynamic_supply_uses_validity_route_and_keeps_the_original_challenge(self):
        self.snap['cases'][0]['task_contract']['goal'] = '为周末亲子观影比较动画晚场的价格'
        self.snap['cases'][0]['query'] = '周末带孩子看动画片，帮我从附近头脑特工队 2 的晚场里挑个便宜的。'
        self.snap = refreeze(self.snap, self.item, self.group)
        finding = issue('item', ['validity'])
        finding.update(route='task_design', evidence='具名影片周末未必仍有晚场，价格比较缺候选。',
                       suggestion='按当次可查的动画晚场形成比较范围。', protected=['周末、晚场和比价'])
        self.item['issues'] = [finding]
        result = self.evaluate()
        self.assertEqual(result['status'], 'needs_revision')
        self.assertEqual(result['repair_packet'][0]['protected'], ['周末、晚场和比价'])
        self.snap['cases'][0]['query'] = '周末附近有什么动画片晚场？有几场可选的话帮我比比价格。'
        self.snap['cases'][0]['rubrics'] = ['核对同次查询的晚场和票价。候选不足须说明，本次无法验证比价考点。']
        self.snap = refreeze(self.snap, self.item, self.group)
        self.item['issues'] = []
        self.item['items'][0]['evidence']['context'] = '对象由当次周末排片确定，按返回票价对照。'
        self.assertEqual(self.evaluate()['status'], 'passed')

    def test_scores_are_only_exact_zero_one_two_integers(self):
        for value in (0, 1, 2):
            self.assertTrue(h.score(value))
        for value in (-1, 3, 4, 5, True, False, 1.0, None, '1'):
            self.assertFalse(h.score(value), repr(value))
            self.item['items'][0]['scores']['context'] = value
            with self.assertRaisesRegex(ValueError, 'integer scores'):
                self.evaluate()

    def test_old_rules_rejected_even_when_all_numeric_ones_would_now_pass(self):
        legacy = copy.deepcopy(self.snap)
        legacy['rule_version'] = 'query-harness-v1'
        legacy['input_hash'] = h.digest({k: v for k, v in legacy.items() if k != 'input_hash'})
        for row in self.item['items']:
            row['scores'] = {a: 1 for a in h.AXES}
        with self.assertRaisesRegex(ValueError, 'Unsupported rule_version'):
            h.evaluate(legacy, self.item, self.group)
        for report in (self.item, self.group):
            saved = report['rule_version']
            report['rule_version'] = 'query-harness-v1'
            with self.assertRaisesRegex(ValueError, 'stale or mismatched: rule_version'):
                self.evaluate()
            report['rule_version'] = saved

    def test_zero_is_valid_failure_not_invalid_or_averaged_away(self):
        self.item['items'][0]['scores']['load'] = 0
        self.item['issues'] = [issue('item', ['load'])]
        result = self.evaluate()
        self.assertEqual(result['status'], 'needs_revision')
        self.assertEqual(result['case_grades']['q0'], 0)
        self.assertEqual(result['zero_count'], 1)
        self.assertEqual(result['two_count'], 9)
        self.assertEqual(result['set_grade'], 2)
        self.assertEqual(result['repair_packet'][0]['cases'], [self.snap['cases'][0]])

    def test_set_zero_blocks_all_perfect_items_without_demoting_them(self):
        self.group['dimensions']['G2']['score'] = 0
        self.group['issues'] = [issue('set', ['G2'], ['q0', 'q1'])]
        result = self.evaluate()
        self.assertEqual(result['status'], 'needs_revision')
        self.assertEqual(result['set_grade'], 0)
        self.assertEqual(result['set_grades']['G2'], 0)
        self.assertEqual(result['two_count'], 10)
        self.assertEqual(set(result['case_grades'].values()), {2})

    def test_zero_requires_actionable_issue_for_exact_criterion(self):
        self.item['items'][0]['scores']['load'] = 0
        self.item['issues'] = [issue('item', ['context'])]
        with self.assertRaisesRegex(ValueError, 'must_fix issue for load'):
            self.evaluate()
        self.item['items'][0]['scores']['load'] = 2
        self.item['issues'] = []
        self.group['dimensions']['G2']['score'] = 0
        self.group['issues'] = [issue('set', ['G1'])]
        with self.assertRaisesRegex(ValueError, 'actionable issue for G2'):
            self.evaluate()

    def test_two_ones_may_remain_without_trim_requirement(self):
        self.set_ones(2)
        result = self.evaluate()
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['one_count'], 2)
        self.assertEqual(result['two_count'], 8)
        self.assertEqual(result['repair_packet'], [])
        self.assertEqual(result['one_limits'], {'normal': 2, 'maximum': 3})
        self.assertNotIn('mean_case_grade', result)

    def test_third_one_requires_reason_fourth_cannot_be_justified_away(self):
        self.set_ones(3)
        with self.assertRaisesRegex(ValueError, 'above 20%'):
            self.evaluate()
        self.item['one_share_reason'] = '三题轻微冗余有合理业务边界，保留可接受'
        self.assertEqual(self.evaluate()['status'], 'passed')
        self.set_ones(4)
        result = self.evaluate()
        self.assertEqual(result['status'], 'needs_revision')
        self.assertIn('Too many 1-point cases: 4', result['blockers'])
        self.assertTrue(result['repair_packet'])

    def test_set_ones_do_not_consume_case_quota(self):
        for key, dim in self.group['dimensions'].items():
            if key != 'G6':
                dim['score'] = 1
        result = self.evaluate()
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['set_grade'], 1)
        self.assertEqual(result['one_count'], 0)
        self.assertEqual(result['two_count'], 10)
        self.assertEqual(result['repair_packet'], [])

    def test_seventy_case_quota_counts_cases_not_four_axes(self):
        template_case = self.snap['cases'][0]
        template_review = self.item['items'][0]
        self.snap['cases'] = [dict(copy.deepcopy(template_case), id='q' + str(i)) for i in range(70)]
        self.item['items'] = [dict(copy.deepcopy(template_review), id=c['id']) for c in self.snap['cases']]
        ids = [c['id'] for c in self.snap['cases']]
        self.item['covered_ids'] = ids[:]
        self.group['covered_ids'] = ids[:]
        self.group['dimensions']['G8']['score'] = 'N/A'
        self.group['actual_templates'] = {cid: 'ABCDE'[i % 5] for i, cid in enumerate(ids)}
        self.snap = refreeze(self.snap, self.item, self.group)
        for row in self.item['items'][:14]:
            row['scores'] = {axis: 1 for axis in h.AXES}
        result = self.evaluate()
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['one_count'], 14)
        self.assertEqual(result['one_limits'], {'normal': 14, 'maximum': 21})
        self.set_ones(21)
        self.item['one_share_reason'] = '少量可接受边界的批次理由'
        self.assertEqual(self.evaluate()['status'], 'passed')
        self.set_ones(22)
        self.assertEqual(self.evaluate()['status'], 'needs_revision')

    def test_allowed_style_exception_scored_two_needs_no_quota(self):
        self.item['items'][0]['evidence']['user_voice'] = '少量工作礼貌表达符合场景；允许风格可得2分'
        result = self.evaluate()
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['one_count'], 0)

    def test_validity_must_fix_blocks_even_with_acceptable_style(self):
        self.set_ones(1)
        self.item['issues'] = [issue('item', ['validity'])]
        result = self.evaluate()
        self.assertEqual(result['status'], 'needs_revision')
        self.assertEqual(result['case_grades']['q0'], 1)
        self.assertEqual(result['repair_packet'][0]['criteria'], ['validity'])

    def test_unverified_material_still_waits_with_all_twos(self):
        self.item['items'][0].update(protections_ok=False, unresolved=['必要材料不可获取'])
        result = self.evaluate()
        self.assertEqual(result['status'], 'waiting_evidence')
        self.assertFalse(result['expression_passed'])
        self.assertEqual(result['repair_packet'][0]['route'], 'task_design')

    def test_g6_not_applicable_to_explicit_or_single_turn_implicit(self):
        self.group['dimensions']['G6']['score'] = 2
        with self.assertRaisesRegex(ValueError, 'must be N/A: G6'):
            self.evaluate()
        self.group['dimensions']['G6']['score'] = 'N/A'
        self.snap['mode'] = 'implicit'
        for c in self.snap['cases']:
            c.update(turns=[c['query']], robustness={})
        self.snap = refreeze(self.snap, self.item, self.group)
        result = self.evaluate()
        self.assertEqual(result['set_grade'], 2)
        self.assertNotIn('G6', result['set_grades'])
        self.assertFalse(result['formal_delivery_eligible'])

    def test_g6_requires_score_when_multiturn_implicit(self):
        self.snap['mode'] = 'implicit'
        for c in self.snap['cases']:
            c.update(turns=[c['query']], robustness={})
        self.snap['cases'][0]['turns'].append('选第二个')
        self.snap = refreeze(self.snap, self.item, self.group)
        with self.assertRaisesRegex(ValueError, 'Applicable dimension needs integer score'):
            self.evaluate()
        self.group['dimensions']['G6']['score'] = 1
        self.assertEqual(self.evaluate()['set_grade'], 1)

    def test_g8_na_only_when_no_depth(self):
        self.group['dimensions']['G8']['score'] = 'N/A'
        with self.assertRaisesRegex(ValueError, 'Applicable dimension needs integer score'):
            self.evaluate()
        for c in self.snap['cases']:
            c['dimension'] = 'breadth'
        self.snap = refreeze(self.snap, self.item, self.group)
        result = self.evaluate()
        self.assertNotIn('G8', result['set_grades'])
        self.assertEqual(result['set_grade'], 2)

    def test_missing_or_wrong_role_issue_criteria_rejected(self):
        for criteria in ([], ['G1'], ['unknown']):
            self.item['issues'] = [issue('item', criteria)]
            with self.assertRaisesRegex(ValueError, 'valid review criteria'):
                self.evaluate()
        self.item['issues'] = [issue('item', ['load'])]
        del self.item['issues'][0]['criteria']
        with self.assertRaisesRegex(ValueError, 'valid review criteria'):
            self.evaluate()

    def test_missing_dimension_or_case_or_independence_is_rejected(self):
        saved = self.item['items'][0]['scores'].pop('fit')
        with self.assertRaisesRegex(ValueError, 'Four integer scores'):
            self.evaluate()
        self.item['items'][0]['scores']['fit'] = saved
        self.group['covered_ids'] = self.group['covered_ids'][:-1]
        with self.assertRaisesRegex(ValueError, 'cover all case ids'):
            self.evaluate()
        self.group['covered_ids'] = self.item['covered_ids'][:]
        self.group['reviewer_id'] = self.item['reviewer_id']
        with self.assertRaisesRegex(ValueError, 'Two independent'):
            self.evaluate()


if __name__ == '__main__':
    unittest.main()
