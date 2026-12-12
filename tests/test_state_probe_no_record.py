"""mashu state-probe --no-record：手动自测只测速，不写 events(state-probe)；默认仍记录（check.sh 与发布门禁的基线不受影响）。

全部用 mock 替换 state_probe，不读真实 state/，不写数据库。
"""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'mashu'))
import studio  # noqa: E402


def _fake_result(code):
    return dict(status='pass', seconds=0.5, limit=5.0, error='', code=str(code), sha='abc123',
                load=None, load1=None, ncpu=4, phases={}, verdict='', baseline=None, retest=None,
                baseline_seconds=None, warn=False)


class TestStateProbeNoRecord(unittest.TestCase):
    def _code_dir(self):
        d = Path(tempfile.mkdtemp(prefix='mashu-probe-code-'))
        (d / 'mashu').mkdir()
        (d / 'mashu' / 'studio.py').write_text('')
        return d

    def test_parser_flag_defaults_to_record(self):
        parser = studio.build_parser()[0]  # 返回 (主解析器, 子命令组, reply, forward)
        self.assertTrue(parser.parse_args(['state-probe', '--no-record']).no_record)
        self.assertFalse(parser.parse_args(['state-probe']).no_record)

    def test_cli_records_by_default_and_skips_with_flag(self):
        code = self._code_dir()
        for argv_extra, expect_record in (([], True), (['--no-record'], False)):
            args = studio.build_parser()[0].parse_args(['state-probe', '--code', str(code)] + argv_extra)
            with mock.patch.object(studio, 'state_probe', return_value=_fake_result(code)) as sp:
                with contextlib.redirect_stdout(io.StringIO()):
                    studio.cmd_state_probe(args)
            self.assertIs(sp.call_args.kwargs['record'], expect_record, argv_extra)


if __name__ == '__main__':
    unittest.main()
