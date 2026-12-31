"""login() on Garmin's two-step verification page, with a stand-in for the browser."""

import io
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from garmin_client.client import CONNECT_URL, SSO_LOGIN_URL, GarminClient

SIGN_IN = SSO_LOGIN_URL
CODE_PAGE = "https://sso.garmin.com/portal/sso/en-US/mfa?clientId=GarminConnect"
real_sleep = time.sleep


class FakeGarmin:
    """The code page as Garmin serves it: a wrong code leaves an error on the
    page, and leaving the page goes back to the sign-in form."""

    window_handles = ["tab"]
    current_window_handle = "tab"

    def __init__(self):
        self.current_url = SIGN_IN
        self.rejected = False
        self.codes = []
        self.left_code_page = False

    def find_element(self, _by, selector):
        element = MagicMock()
        if selector == 'button[type="submit"]':
            element.click.side_effect = lambda: setattr(self, "current_url", CODE_PAGE)
        return element

    def execute_script(self, script):
        return self.rejected if "submit.disabled" in script else None

    def delete_all_cookies(self):
        pass

    def get(self, url):
        if url == CONNECT_URL and self.current_url == CODE_PAGE:
            self.left_code_page = True
            self.current_url = SIGN_IN

    def enter(self, code):
        self.codes.append(code)
        if code == "123456":
            self.current_url = CONNECT_URL
        else:
            self.rejected = True


class TestMfaLogin(unittest.TestCase):
    def login(self, stdin=None, polls=100, headless=True, env=None, on_input=None):
        """Run login() with `stdin` as the codes sent to it. Returns (result, garmin, client, output)."""
        garmin = FakeGarmin()
        profile = tempfile.TemporaryDirectory(prefix="garmin-test-profile-")
        self.addCleanup(profile.cleanup)
        client = GarminClient("test@example.com", "pw", profile_dir=Path(profile.name), headless=headless)
        client._launch_browser = lambda: setattr(client, "_driver", garmin)
        client._uc_navigate = lambda *args: None
        client._submit_mfa_code = garmin.enter
        client._save_session = lambda: None
        client._post_login_setup = lambda: True

        codes = iter(stdin or [])

        def fake_input(_prompt):
            if on_input:
                on_input()
            try:
                return next(codes)
            except StopIteration:
                raise EOFError from None

        output = io.StringIO()
        with (
            patch("garmin_client.client.time.sleep", lambda _s: real_sleep(0.001)),
            patch("garmin_client.client.sys.stdin", io.StringIO()),
            patch("builtins.input", fake_input),
            patch.dict(os.environ, env or {}),
            redirect_stdout(output),
        ):
            if env is None:
                os.environ.pop("GARMIN_MFA_STDIN", None)
            result = client.login(timeout_ms=polls * 1000)
        return result, garmin, client, output.getvalue()

    def test_code_sent_on_stdin(self):
        result, garmin, _, output = self.login(["123456"], env={"GARMIN_MFA_STDIN": "1"})
        self.assertTrue(result)
        self.assertEqual(garmin.codes, ["123456"])
        self.assertIn("MFA required!", output)

    def test_stays_on_the_code_page_while_waiting(self):
        result, garmin, _, _ = self.login(
            ["123456"], polls=2000, env={"GARMIN_MFA_STDIN": "1"}, on_input=lambda: real_sleep(0.3)
        )
        self.assertFalse(garmin.left_code_page)
        self.assertTrue(result)

    def test_asks_again_after_a_rejected_code(self):
        result, garmin, _, output = self.login(["000000", "123456"], env={"GARMIN_MFA_STDIN": "1"})
        self.assertTrue(result)
        self.assertEqual(garmin.codes, ["000000", "123456"])
        self.assertEqual(output.count("MFA code rejected"), 1)

    def test_stops_when_nobody_can_enter_a_code(self):
        result, garmin, client, output = self.login()
        self.assertFalse(result)
        self.assertTrue(client.mfa_required)
        self.assertEqual(garmin.codes, [])
        self.assertIn("no terminal or browser window", output)
        self.assertNotIn("Still waiting", output)

    def test_visible_browser_without_a_terminal_still_waits(self):
        result, _, client, output = self.login(headless=False, polls=20)
        self.assertFalse(result)
        self.assertFalse(client.mfa_required)
        self.assertIn("enter code in the browser window", output)
        self.assertIn("Still waiting", output)


if __name__ == "__main__":
    unittest.main()
