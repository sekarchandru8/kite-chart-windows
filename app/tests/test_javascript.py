"""Runs the page's JavaScript tests (app/tests/js/*.test.js) with Node's built-in
test runner, so `python -m unittest discover -s app/tests` covers them too.
Skipped (not failed) when Node.js isn't installed: https://nodejs.org."""

import glob
import os
import re
import shutil
import subprocess
import unittest

JS_TESTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "js")


class JavaScriptTests(unittest.TestCase):
    def test_page_scripts(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not installed (https://nodejs.org)")
        version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
        if int(re.match(r"v(\d+)", version).group(1)) < 18:
            self.skipTest(f"Node.js {version} is too old for node:test (needs 18+)")
        files = sorted(glob.glob(os.path.join(JS_TESTS, "*.test.js")))
        self.assertTrue(files, "no JavaScript test files found")
        r = subprocess.run([node, "--test", "--test-reporter=tap", *files], capture_output=True, text=True, encoding="utf-8", timeout=300)
        failed = [line for line in r.stdout.splitlines() if line.startswith("not ok")]
        self.assertEqual(r.returncode, 0, "\n".join(failed) + "\n\n" + r.stdout[-6000:] + r.stderr[-2000:])
        passed = re.search(r"^# pass (\d+)", r.stdout, re.M)
        self.assertTrue(passed and int(passed.group(1)) >= 23, r.stdout[-2000:])


if __name__ == "__main__":
    unittest.main()
