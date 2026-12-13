"""消息区刷新不打断卡片里的输入（12-13 用户：多题卡「其他」输入框打字时经常失焦）。

拦的真实问题：轮询重画 #messages / 收件箱时整块 innerHTML 替换，只恢复了批复/驳回框的焦点，
多题卡「其他」、开工卡备注会丢焦点；输入法拼字中途被重画会打断。
"""
import pathlib
import shutil
import subprocess
import unittest


class TypingFocusTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), '需要 Node.js 验证网页交互')
    def test_skip_rerender_while_typing_and_restore_focus(self):
        app = (pathlib.Path(__file__).resolve().parents[1] / 'web/app.js').read_text(encoding='utf-8')
        helper = app[app.index('let typingAt = 0'):app.index('function renderMessages(')]
        script = r'''
const assert = require('node:assert/strict');
const handlers = {};
let now = 100000;
Date.now = () => now;
const CSS = { escape: (s) => String(s) };
function mkInput(attrs) {
  const el = { dataset: {}, value: '', selectionStart: 0, selectionEnd: 0, focused: false, sel: null,
    matches: (q) => q === 'input,textarea',
    focus() { document.activeElement = el; },
    setSelectionRange(s, e) { el.selectionStart = s; el.selectionEnd = e; } };
  Object.assign(el.dataset, attrs);
  return el;
}
const document = { activeElement: null, addEventListener: (t, fn) => { handlers[t] = fn; } };
''' + helper + r'''
// 盒子：contains 判断活动元素是否在里面；querySelector 按选择器找重画后的新输入框
let inside = [];
const box = { contains: (x) => inside.includes(x), querySelector: (sel) => inside.find((x) => x.sel === sel) || null };

// 1. 「其他」输入框里刚打过字 → 视为正在打字，不重画
const other = mkInput({ qOther: '581', q: '1' });
inside = [other];
document.activeElement = other;
handlers.input({ target: other });
assert.equal(busyTyping(box), true);
// 停手 5 秒 → 可以重画
now += 5000;
assert.equal(busyTyping(box), false);
// 输入法拼字中 → 不管多久都不重画
handlers.compositionstart();
now += 10000;
assert.equal(busyTyping(box), true);
handlers.compositionend();
now += 5000;
assert.equal(busyTyping(box), false);

// 2. 重画后找回同一题的「其他」框：内容（含末尾空格）、焦点、选区都恢复
other.value = '你还是通过ai生图 ';
other.selectionStart = other.selectionEnd = 6;
const snap = focusSnap(box);
assert.ok(snap.sel.includes('data-q-other="581"') && snap.sel.includes('data-q="1"'));
const fresh = mkInput({ qOther: '581', q: '1' });
fresh.sel = snap.sel;
fresh.value = '你还是通过ai生图';            // 重画按状态里的去空格值渲染
inside = [fresh];
document.activeElement = null;
focusRestore(box, snap);
assert.equal(fresh.value, '你还是通过ai生图 ');
assert.equal(document.activeElement, fresh);
assert.equal(fresh.selectionStart, 6);

// 3. 开工卡备注框同样能找回
const note = mkInput({ kickNote: '2956' });
inside = [note];
document.activeElement = note;
const snap2 = focusSnap(box);
assert.equal(snap2.sel, '[data-kick-note="2956"]');

// 4. 不认识的输入框（例如搜索框不在盒子里）不处理
document.activeElement = mkInput({});
assert.equal(focusSnap(box), null);
'''
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
