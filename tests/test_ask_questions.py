"""多问题请示（#37，像 Claude 的提问）：一张卡多题、每题选项可点、网页一次提交；CLI reply --answers 与网页对等。

覆盖：
- AC-1/2：多题卡存 meta.questions；只答一部分时卡不结案、报出缺的题号；答全后结案，回复文本含每题答案，meta.answers 有结构化结果。
- AC-3：「其他」自由文字计入该题答案（by_option=False）；字母作答同 --choice。
- AC-4：reply --answers 与网页 /api/answer 走同一条路径（answer_report）；缺题号报错且不结案。
- AC-5：旧的 --options 卡片行为不变（回归）；普通文字回复多题卡照常可用。
- AC-6：非法输入（题数 > 4、选项 < 2、recommend 不在选项里、和 --options 同用）给出可读报错。
- 多题卡不会被用户在对话里随口一句话收掉（普通请示会收，作对照）。

  python3 -m unittest tests.test_ask_questions -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
from test_studio import Base  # noqa: E402

RAW_QUESTIONS = [
    {'header': '测试环境', 'question': '测试环境现在怎么办？',
     'options': [{'label': '现在收尾', 'description': '撤回槽 2 的 Secret'}, {'label': '先保留', 'description': '都不动'}],
     'recommend': '现在收尾'},
    {'header': '发布节奏', 'question': '下一版什么时候发？',
     'options': ['本周五', '下周一', {'label': '不急', 'description': '等 #37 合回后再说'}]},
    {'header': '文案', 'question': '文案用哪一版？', 'options': ['A 版', 'B 版']},
    {'header': '日志', 'question': '要不要保留调试日志？', 'options': ['保留', '去掉']},
]


def _q(n=2):
    return studio.check_questions(RAW_QUESTIONS[:n])


class QuestionRules(Base):
    """结构校验与参数解析：不需要数据库内容。"""

    def test_valid_list_is_normalised(self):
        qs = _q(2)
        self.assertEqual(len(qs), 2)
        self.assertEqual(qs[0]['recommend'], '现在收尾')
        self.assertEqual(qs[0]['options'][0], {'label': '现在收尾', 'description': '撤回槽 2 的 Secret'})
        self.assertEqual(qs[1]['options'][0], {'label': '本周五'})          # 字符串选项当 label
        self.assertNotIn('recommend', qs[1])

    def test_wrapped_object_and_four_questions_ok(self):
        self.assertEqual(len(studio.check_questions({'questions': RAW_QUESTIONS})), 4)

    def _bad(self, data, *needles):
        with self.assertRaises(studio.MashuError) as cm:
            studio.check_questions(data)
        self.assertEqual(cm.exception.code, 'invalid_questions')
        for n in needles:
            self.assertIn(n, cm.exception.message)

    def test_rejects_bad_shapes(self):
        q = _q(1)[0]
        self._bad([], '问题数')
        self._bad(RAW_QUESTIONS + RAW_QUESTIONS[:1], '问题数')                  # 5 题
        self._bad([dict(q, options=[{'label': '只有一个'}])], '选项要 2–4 个')
        self._bad([dict(q, options=[{'label': str(i)} for i in range(5)])], '选项要 2–4 个')
        self._bad([dict(q, question='')], 'question')
        self._bad([dict(q, options=[{'description': '没写 label'}, {'label': 'B'}])], 'label')
        self._bad([dict(q, options=[{'label': 'A'}, {'label': 'A'}])], '重复')
        self._bad([dict(q, recommend='不存在')], 'recommend', '不在它的选项里')

    def test_parse_accepts_json_text_and_file(self):
        self.assertEqual(studio.parse_questions(json.dumps(RAW_QUESTIONS[:2])), _q(2))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'q.json'
            p.write_text(json.dumps({'questions': RAW_QUESTIONS[:1]}), encoding='utf-8')
            self.assertEqual(studio.parse_questions(str(p)), _q(1))
        with self.assertRaises(studio.MashuError) as cm:
            studio.parse_questions('/no/such/file.json')
        self.assertEqual(cm.exception.code, 'invalid_questions')
        self.assertIsNone(studio.parse_questions(None))

    def test_answers_arg_must_be_object(self):
        self.assertEqual(studio.parse_answers_arg('{"1":"现在收尾"}'), {'1': '现在收尾'})
        self.assertIsNone(studio.parse_answers_arg(None))
        for bad in ('[1,2]', '{不是json', '"x"'):
            with self.assertRaises(studio.MashuError) as cm:
                studio.parse_answers_arg(bad)
            self.assertEqual(cm.exception.code, 'invalid_answers')


class QuestionCards(Base):
    """数据库里的多题卡：创建、作答、结案、回复文本。"""

    def setUp(self):
        super().setUp()
        self.qs = _q(4)
        self.rid = self._card(self.qs)

    def _card(self, qs, text='测试环境与发布节奏等 4 题，请在网页上点选'):
        r = studio.create_report(self.conn, 'ask', None, None, None, text, holder='executive',
                                 meta=dict(questions=qs), msg_type='ask')
        return r['id']

    def test_card_stores_questions_and_no_options(self):
        r = studio.report(self.conn, self.rid)
        self.assertEqual(json.loads(r['meta'])['questions'], self.qs)
        self.assertEqual(studio.report_options(r), [])
        self.assertEqual(r['status'], 'open')

    def test_partial_answer_is_refused_and_card_stays_open(self):
        with self.assertRaises(studio.MashuError) as cm:
            studio.answer_report(self.conn, self.rid, None, '', answers={'1': '现在收尾', '2': '本周五', '4': '保留'})
        self.assertEqual(cm.exception.code, 'missing_answers')
        self.assertEqual(cm.exception.data['missing'], [3])                   # 报出缺的题号
        self.assertEqual(studio.report(self.conn, self.rid)['status'], 'open')

    def test_full_answer_closes_card_with_composed_text_and_structure(self):
        studio.answer_report(self.conn, self.rid, None, '', answers={'1': '现在收尾', '2': '下周一', '3': 'B 版', '4': '去掉'})
        r = studio.report(self.conn, self.rid)
        self.assertEqual(r['status'], 'answered')
        lines = r['answer'].splitlines()
        self.assertEqual(lines, ['1. 测试环境：现在收尾', '2. 发布节奏：下周一', '3. 文案：B 版', '4. 日志：去掉'])
        meta = json.loads(r['meta'])
        self.assertEqual(meta['answers']['1'], {'question': '测试环境现在怎么办？', 'answer': '现在收尾', 'by_option': True})
        self.assertTrue(meta['answers']['4']['by_option'])

    def test_letter_answer_maps_to_option_like_choice(self):
        studio.answer_report(self.conn, self.rid, None, '', answers={'1': 'a', '2': 'C', '3': 'b', '4': 'B'})
        r = studio.report(self.conn, self.rid)
        self.assertEqual(r['answer'].splitlines(),
                         ['1. 测试环境：现在收尾', '2. 发布节奏：不急', '3. 文案：B 版', '4. 日志：去掉'])
        self.assertTrue(json.loads(r['meta'])['answers']['3']['by_option'])

    def test_other_text_counts_as_answer(self):
        studio.answer_report(self.conn, self.rid, None, '', answers={'1': '现在收尾', '2': '之后再定', '3': '第三版，新写的', '4': '保留'})
        r = studio.report(self.conn, self.rid)
        self.assertIn('2. 发布节奏：其他（之后再定）', r['answer'])
        self.assertIn('3. 文案：其他（第三版，新写的）', r['answer'])
        self.assertEqual(json.loads(r['meta'])['answers']['2'],
                         {'question': '下一版什么时候发？', 'answer': '之后再定', 'by_option': False})

    def test_bad_question_numbers_and_blank_values_are_reported(self):
        with self.assertRaises(studio.MashuError) as cm:
            studio.answer_report(self.conn, self.rid, None, '', answers={'9': 'x'})
        self.assertEqual(cm.exception.code, 'invalid_answers')
        with self.assertRaises(studio.MashuError) as cm:
            studio.answer_report(self.conn, self.rid, None, '', answers={'x': 'y'})
        self.assertEqual(cm.exception.code, 'invalid_answers')
        with self.assertRaises(studio.MashuError) as cm:           # 空白等于没答
            studio.answer_report(self.conn, self.rid, None, '', answers={'1': '现在收尾', '2': '  ', '3': 'a', '4': '保留'})
        self.assertEqual(cm.exception.data['missing'], [2])
        self.assertEqual(studio.report(self.conn, self.rid)['status'], 'open')

    def test_cli_reply_answers_matches_web_path(self):
        """AC-4：reply --answers（reply_report）与网页 /api/answer（answer_report）结果一致。"""
        answers = {'1': '现在收尾', '2': '本周五', '3': '第三版', '4': '去掉'}
        web = self.rid
        studio.answer_report(self.conn, web, None, '', answers=answers)
        cli = self._card(self.qs)
        res = studio.reply_report(self.conn, cli, None, text='', answers=answers)
        self.assertEqual(res['status'], 'answered')
        a, b = studio.report(self.conn, web), studio.report(self.conn, cli)
        self.assertEqual(a['answer'], b['answer'])
        self.assertEqual(json.loads(a['meta'])['answers'], json.loads(b['meta'])['answers'])

    def test_reply_rejects_answers_with_choice_and_hints_flag_when_empty(self):
        with self.assertRaises(studio.MashuError) as cm:
            studio.reply_report(self.conn, self.rid, None, text='', choice='A', answers={'1': 'x'})
        self.assertEqual(cm.exception.code, 'usage_error')
        with self.assertRaises(studio.MashuError) as cm:
            studio.reply_report(self.conn, self.rid, None, text='')
        self.assertIn('--answers', cm.exception.fix)
        self.assertEqual(studio.report(self.conn, self.rid)['status'], 'open')

    def test_plain_text_reply_still_closes_multi_question_card(self):
        """文字回复（例如「都先别动」）照常可用，不用逐题作答。"""
        res = studio.reply_report(self.conn, self.rid, None, text='都先别动，我想清楚再说')
        self.assertEqual(res['status'], 'answered')
        self.assertEqual(studio.report(self.conn, self.rid)['answer'], '都先别动，我想清楚再说')

    def test_inbox_lists_questions_and_answer_hint(self):
        item = studio._format_inbox_report(self.conn, studio.report(self.conn, self.rid), 'executive')
        self.assertEqual(len(item['questions']), 4)
        self.assertIn('--answers', item['suggested_action'])


class ChatDoesNotCloseQuestionCard(Base):
    """用户在对话里随口一句话：普通请示会被收起，多题卡不会（只能点选项或 --answers）。"""

    def _open_card(self, **kw):
        r = studio.create_report(self.conn, 'ask', None, None, None, '请示正文', holder='executive', msg_type='ask', **kw)
        # 对话频道是主对话（无功能），源头角色按子脑算，才会被 user_chat 当成这个对话里的卡
        self.conn.execute('UPDATE reports SET source_role="producer", created_at=created_at-300 WHERE id=?', (r['id'],))
        self.conn.commit()
        return r['id']

    def test_plain_ask_is_closed_by_chat_but_question_card_is_not(self):
        plain = self._open_card(options=['A', 'B'])
        multi = self._open_card(meta=dict(questions=_q(2)))
        studio.user_chat(self.conn, 'assistant', '随便聊聊', 'assistant')
        self.assertEqual(studio.report(self.conn, plain)['status'], 'answered')   # 对照：普通请示照常收起
        self.assertEqual(studio.report(self.conn, multi)['status'], 'open')


class OptionsCardUnchanged(Base):
    """AC-5：旧的 --options 单问题卡行为不变。"""

    def test_options_card_still_answers_by_text_and_has_no_answers_meta(self):
        r = studio.create_report(self.conn, 'ask', None, None, None, '选哪个？', holder='executive',
                                 options=['方案A', '方案B'], msg_type='ask', meta=dict(recommend='方案A'))
        studio.answer_report(self.conn, r['id'], None, '方案B')
        got = studio.report(self.conn, r['id'])
        self.assertEqual((got['status'], got['answer']), ('answered', '方案B'))
        self.assertNotIn('answers', json.loads(got['meta']))

    def test_options_card_rejects_answers_payload(self):
        r = studio.create_report(self.conn, 'ask', None, None, None, '选哪个？', holder='executive',
                                 options=['方案A', '方案B'], msg_type='ask')
        with self.assertRaises(studio.MashuError) as cm:
            studio.answer_report(self.conn, r['id'], None, '', answers={'1': 'x'})
        self.assertEqual(cm.exception.code, 'no_questions')
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')


class SendQuestions(Base):
    """send 路径：--questions 与 --options / --recommend / --gate / --type 互斥，入库带 meta.questions。"""

    def setUp(self):
        super().setUp()
        self.cam = studio.camera(self.conn, studio.create_camera(self.conn, 'assistant', None, None, 'p')['id'])

    def test_send_stores_questions_on_report(self):
        res = studio.send_message(self.conn, self.cam, 'user', '两件事请点选', msg_type='ask', questions=_q(2))
        self.assertEqual(json.loads(res['report']['meta'])['questions'], _q(2))
        self.assertEqual(res['report']['msg_type'], 'ask')

    def test_questions_conflict_with_options_recommend_gate_and_type(self):
        cases = [dict(options='A|B'), dict(recommend='A'), dict(gate='prod'), dict(confirm_stage=2), dict(msg_type='fyi')]
        for kw in cases:
            kw = dict(dict(msg_type='ask'), **kw)
            with self.assertRaises(studio.MashuError) as cm:
                studio.send_message(self.conn, self.cam, 'user', '选几个', questions=_q(2), **kw)
            self.assertEqual(cm.exception.code, 'usage_error', kw)


if __name__ == '__main__':
    unittest.main()
