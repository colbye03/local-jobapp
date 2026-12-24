import base64
from contextlib import nullcontext
from email import policy
from email.parser import BytesParser
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import report_email


class ReportEmailTests(unittest.TestCase):
    def test_mobile_html_escapes_contents_and_attaches_markdown(self):
        markdown = "# Status\n\n- <script>bad</script>\n\n1. **Run** `test <arg>`\n"
        message = BytesParser(policy=policy.default).parsebytes(
            base64.urlsafe_b64decode(report_email.build_message("user@example.test", markdown))
        )
        self.assertEqual(message["To"], "user@example.test")
        html = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn('name="viewport"', html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertIn("<ol><li><strong>Run</strong> <code>test &lt;arg&gt;</code></li></ol>", html)
        self.assertEqual(next(message.iter_attachments()).get_content_type(), "text/markdown")

    @unittest.skipIf(importlib.util.find_spec("google_auth_oauthlib") is None,
                     "Google client dependencies are installed on the mini PC.")
    def test_partial_google_consent_does_not_save_send_token(self):
        class Flow:
            def run_local_server(self, **kwargs):
                raise Warning("Gmail send scope was omitted")

        with tempfile.TemporaryDirectory() as directory:
            token = Path(directory) / "token.json"
            with patch.object(report_email, "SEND_TOKEN", token), \
                 patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file",
                       return_value=Flow()):
                with self.assertRaisesRegex(RuntimeError, "did not grant all requested scopes"):
                    report_email.authorize()
            self.assertFalse(token.exists())

    @unittest.skipIf(importlib.util.find_spec("googleapiclient") is None,
                     "Google client dependencies are installed on the mini PC.")
    def test_uncertain_send_is_never_retried(self):
        class Request:
            def __init__(self, value=None, error=None):
                self.value = value
                self.error = error

            def execute(self, num_retries):
                if self.error:
                    raise self.error
                return self.value

        class Api:
            def users(self):
                return self

            def messages(self):
                return self

            def getProfile(self, **kwargs):
                return Request({"emailAddress": "user@example.test"})

            def send(self, **kwargs):
                return Request(error=OSError("response lost"))

        class Identity:
            status_code = 200

            def json(self):
                return {"email_verified": True, "email": "user@example.test"}

        class Session:
            def __init__(self, credentials):
                pass

            def get(self, *args, **kwargs):
                return Identity()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "report.md"
            path.write_text("# Report", encoding="utf-8")
            token = root / "permission-test.json"
            token.touch()
            with patch.object(report_email, "ROOT", root), \
                 patch.object(report_email, "SEND_STATE", root / "state.json"), \
                 patch.object(report_email, "SEND_TOKEN", token), \
                 patch.object(report_email.gmail_reader, "gmail_lock", return_value=nullcontext()), \
                 patch.object(report_email.gmail_reader, "credentials_for_scan", return_value=object()), \
                 patch.object(report_email, "send_credentials", return_value=object()), \
                 patch("googleapiclient.discovery.build", return_value=Api()), \
                 patch("google.auth.transport.requests.AuthorizedSession", Session):
                _, digest = report_email.preview(path)
                path.write_text("# Changed", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "changed after review"):
                    report_email.send(path, digest)
                path.write_text("# Report", encoding="utf-8")
                with self.assertRaises(OSError):
                    report_email.send(path, digest)
                with self.assertRaisesRegex(RuntimeError, "uncertain outcome"):
                    report_email.send(path, digest)


if __name__ == "__main__":
    unittest.main()
