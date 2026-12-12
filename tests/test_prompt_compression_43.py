"""测试 #43 提示词压缩版断言（#2114 选 A：保留压缩版 68a01c6，预算 6920 不动）。

压缩版改了措辞、合并了界面截图规则；这里把压缩后仍然要守住的规则钉住，防止以后改提示词时悄悄丢掉。
只新增本功能自己的断言，不改别的功能的用例（#27 的 6920 总字数上限仍在 test_parallel_worktree_collab 里）。
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROMPTS = ROOT / 'mashu' / 'prompts'


def _read(name):
    return (PROMPTS / name).read_text()


class CompressedPromptPinsTest(unittest.TestCase):
    """压缩版三份提示词（crew / direct / producer）的关键规则。"""

    def test_crew_keeps_asking_and_waiting_rules(self):
        crew = _read('crew.md')
        self.assertIn('问题写在回复末尾等回话', crew)            # 开放式讨论不发卡
        self.assertIn('只有明确选项的拍板才发卡', crew)
        self.assertIn('不写「回 A/B/C」', crew)
        self.assertIn('请示后不空等', crew)
        self.assertIn('30 分钟没回复会挂起', crew)
        self.assertIn('`mashu finish --reason "等请示 #N 回复"`', crew)

    def test_crew_keeps_stop_pause_priority_and_handoff_tail(self):
        crew = _read('crew.md')
        self.assertIn('用户原话里的「停 / 暂停」优先于更早的卡片批复：按时间更近的指示执行，并 `mashu send up` 说明依据', crew)
        self.assertIn('末两行写「下一步：…」「需要你：…」', crew)

    def test_crew_and_direct_keep_result_first_delivery_rule(self):
        for name in ('crew.md', 'direct.md'):
            text = _read(name)
            self.assertIn('交验收成果：**直接说出来**', text, name)
            self.assertIn('首段写结论', text, name)
            self.assertIn('证据最多 3 件', text, name)
        self.assertIn('界面、游戏、动效', _read('crew.md'))

    def test_direct_keeps_screenshot_gate_merged_into_delivery_rule(self):
        direct = _read('direct.md')
        self.assertIn('按页截图（动效加短录屏 `📎 [名](绝对路径)`）', direct)
        self.assertIn('用 `mashu send up "结论\\n![说明](绝对路径)" --type ask --options "确认|还要改（写清哪页哪里）" --recommend A` 请确认', direct)
        self.assertIn('**收到确认前不标完成、不 finish**', direct)
        self.assertIn('不写「回 A/B/C」', direct)

    def test_direct_keeps_continue_and_project_rules(self):
        direct = _read('direct.md')
        self.assertIn('收到「继续 …」按状态摘要和 handoff.md 接着做', direct)
        self.assertIn('`mashu codex`', direct)
        self.assertIn('`mashu send @crew`', direct)
        self.assertIn('避免合回冲突', direct)

    def test_producer_keeps_stop_priority_with_explanation_of_basis(self):
        prod = _read('producer.md')
        self.assertIn('用户原话里的「停 / 暂停」优先于更早的卡片批复：按时间更近的指示执行，并说明依据', prod)

    def test_producer_keeps_release_wording_and_no_restart_button(self):
        prod = _read('producer.md')
        self.assertIn('用户要更新麻薯网页服务', prod)
        self.assertIn('线上版本', prod)
        self.assertIn('由主脑发布', prod)
        self.assertIn('不点重启', prod)
        self.assertIn('--release-sha', prod)

    def test_producer_keeps_result_first_wording(self):
        prod = _read('producer.md')
        self.assertIn('向用户交验收成果：**直接说出来**', prod)
        self.assertIn('结论、达标与否放最前', prod)

    def test_secret_rules_survive_compression(self):
        crew = _read('crew.md')
        self.assertIn('不进聊天或文档', crew)
        self.assertIn('用户发来的验证码也不复述', crew)
        self.assertIn('不泄露密钥或带凭证 URL', _read('producer.md'))

    def test_three_compressed_prompts_stay_within_budget(self):
        total = sum(len(_read(n)) for n in ('crew.md', 'direct.md', 'producer.md'))
        self.assertLessEqual(total, 6920, f'三份压缩版提示词合计 {total} 字，超过 6920 预算')


if __name__ == '__main__':
    unittest.main()
