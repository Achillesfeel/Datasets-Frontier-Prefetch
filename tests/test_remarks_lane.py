import unittest

import direct_run

import argparse
import codecs
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane  # noqa: E402

BAD_NOTES = ['{"pid": 12', '[]', '{"pid": "x"}']


class FakeProc:
    pid = 4321
    returncode = 1

    def __init__(self, interrupt=False):
        self.interrupt = interrupt

    def poll(self):
        if self.interrupt:
            raise KeyboardInterrupt
        return self.returncode


def refuse_reads(monkeypatch, name, times):
    real, left = Path.read_text, [times]

    def read_text(self, *args, **kwargs):
        if self.name == name and left[0] > 0:
            left[0] -= 1
            raise PermissionError(13, 'in use')
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_text)
    monkeypatch.setattr(lane.time, 'sleep', lambda seconds: None)


def make_folders(tmp_path):
    root, folder = tmp_path / 'root', tmp_path / 'lane'
    root.mkdir()
    (folder / 'index').mkdir(parents=True)
    return root, folder


def test_read_lane_retries_a_short_refusal(tmp_path, monkeypatch):
    (tmp_path / 'LANE.json').write_text(json.dumps({'root': 'r'}), encoding='utf-8')
    refuse_reads(monkeypatch, 'LANE.json', 2)
    assert lane.read_lane(tmp_path) == {'root': 'r'}


def test_read_live_retries_a_short_refusal(tmp_path, monkeypatch):
    (tmp_path / 'index').mkdir()
    lane.live_note(tmp_path).write_text(json.dumps({'pid': 5}), encoding='utf-8')
    refuse_reads(monkeypatch, 'LIVE.json', 2)
    assert lane.read_live(tmp_path) == {'pid': 5}


def test_a_lasting_refusal_is_still_reported(tmp_path, monkeypatch):
    (tmp_path / 'LANE.json').write_text(json.dumps({'root': 'r'}), encoding='utf-8')
    refuse_reads(monkeypatch, 'LANE.json', 10 ** 6)
    with pytest.raises(ValueError, match='not a lane'):
        lane.read_lane(tmp_path)


@pytest.mark.parametrize('text', BAD_NOTES)
@pytest.mark.parametrize('left', [[], [4321]])
@pytest.mark.parametrize('interrupt', [False, True])
def test_bad_note_goes_only_when_the_tree_is_gone(tmp_path, monkeypatch, text, left, interrupt):
    root, folder = make_folders(tmp_path)
    note = lane.live_note(folder)

    def stop(proc):
        note.write_text(text, encoding='utf-8')
        return left

    monkeypatch.setattr(lane.subprocess, 'Popen', lambda *a, **k: FakeProc(interrupt))
    monkeypatch.setattr(lane, 'stop_tree', stop)
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            lane.start_holder(root, folder, 'model', 60)
    else:
        assert lane.start_holder(root, folder, 'model', 60)[0] is None
    assert note.exists() == bool(left)


def test_bad_note_goes_when_lane_json_cannot_be_written(tmp_path, monkeypatch, capsys):
    root, folder = make_folders(tmp_path)
    note = lane.live_note(folder)

    def run(cmd, **kwargs):
        (folder / 'count-open').mkdir(exist_ok=True)
        (folder / 'count-open' / 'files.tsv').write_text('', encoding='utf-8')
        return subprocess.CompletedProcess(cmd, 0, '', '')

    def start(*args):
        note.write_text('{"pid": 12', encoding='utf-8')
        return FakeProc(), None

    def fail(*args):
        raise OSError('disk full')

    monkeypatch.setattr(lane.subprocess, 'run', run)
    monkeypatch.setattr(lane, 'missing', lambda model: ([], 'model'))
    monkeypatch.setattr(lane, 'start_holder', start)
    monkeypatch.setattr(lane, 'stop_tree', lambda proc: [])
    monkeypatch.setattr(lane, 'write_lane', fail)
    args = argparse.Namespace(model=None, every=60, reserve=False, gpu_idle=30, note='')
    assert lane.open_lane(args, root, folder) == lane.EXIT_FAILED
    assert 'LANE.json could not be written' in json.loads(capsys.readouterr().out)['error']
    assert not note.exists()


@pytest.mark.parametrize('data', [
    codecs.BOM_UTF16_LE + 'PASS: all confirmed\r\nmore\r\n'.encode('utf-16-le'),
    codecs.BOM_UTF16_BE + 'PASS: all confirmed\r\nmore\r\n'.encode('utf-16-be'),
    codecs.BOM_UTF8 + b'PASS: all confirmed\r\nmore\r\n',
    b'\nPASS: all confirmed\nmore\n',
])
def test_verdict_is_read_in_the_encoding_it_was_written(tmp_path, data):
    (tmp_path / 'VERIFY-REPORT.md').write_bytes(data)
    assert lane.verdicts(tmp_path, ['VERIFY-REPORT.md']) == [('VERIFY-REPORT.md', 'PASS: all confirmed')]


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
