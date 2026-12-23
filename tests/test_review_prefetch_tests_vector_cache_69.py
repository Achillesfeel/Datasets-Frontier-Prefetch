"""C718: --vector-cache with --live-index or --keywords-only is refused for its own reason. Exit 2 is every usage
error, so each case is run twice: without the flag it goes through, with it the message names --vector-cache."""
import contextlib
import io
import unittest
import unittest.mock

import test_vector_cache as tvc

mp = tvc.mp


class RefusedForItsOwnReason(tvc.Base):
    def run_main(self, *more):
        """(exit code, stderr, times the holder was asked). No --device or --model-dir, which --live-index refuses too."""
        said, rows = io.StringIO(), [{"ok": True}]
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch.object(mp, "build_live", return_value=rows) as holder, \
                unittest.mock.patch.object(mp, "Embedder", side_effect=AssertionError("a model was loaded")), \
                unittest.mock.patch.object(mp, "missing_parts", return_value=[]):
            try:
                code = mp.main(["--root", str(self.root), "--report", str(self.report), "--out-dir", str(self.out), *more])
            except SystemExit as exc:
                code = exc.code
        return code, said.getvalue(), holder.call_count

    def both(self, *other):
        self.assertEqual(self.run_main(*other)[0], 0, "the control must pass, or exit 2 below proves nothing")
        asked = self.run_main(*other)[2]
        code, said, again = self.run_main(*other, "--vector-cache", str(self.cache))
        self.assertEqual(code, 2)
        self.assertIn("--vector-cache is for meaning ranking", said)
        self.assertFalse(self.cache.exists())
        return asked, again

    def test_a_live_index_run_is_refused_only_because_of_the_cache_flag(self):
        self.assertEqual(self.both("--live-index", str(self.base)), (1, 0), "the holder is asked without the flag, never with it")

    def test_a_keywords_only_run_is_refused_only_because_of_the_cache_flag(self):
        self.assertEqual(self.both("--keywords-only"), (0, 0))
        self.assertTrue((self.out / "a.md").is_file(), "the control wrote its packet")


if __name__ == "__main__":
    unittest.main()
