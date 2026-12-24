"""Exercise the deployed search UI in a clean Edge instance using sample postings."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import subprocess
import tempfile
from threading import Thread

import job_dashboard
import job_product
from test_job_validation import employer_job


def main():
    fixture = [
        employer_job(title="Remote benchmark posting", location="Remote - Texas"),
        employer_job(title="Onsite comparison posting", location="Dallas, TX (Onsite)",
                     url="https://job-boards.greenhouse.io/databricks/jobs/124"),
    ]
    report = job_product.prepare_report(fixture, {}, {}, {}, "start", "end", set())
    checks = r"""<script>
try {
const pick=document.getElementById('job-arrangement'), q=document.getElementById('job-query');
const edit=(node,value)=>{node.value=value;node.dispatchEvent(new Event('input',{bubbles:true}));};
const visible=()=>[...document.querySelectorAll('.job-row:not([hidden])')];
let flags=[];
edit(pick,'remote'); flags.push(visible().length===1 && visible()[0].dataset.search.includes('Remote benchmark'));
visible()[0].querySelector('summary').click(); flags.push(visible()[0].open);
edit(q,'no such role'); flags.push(visible().length===0&&document.getElementById('job-filter-result').textContent.includes('No employer postings'));
edit(q,'');edit(pick,''); flags.push(visible().length===2);
flags.push(document.documentElement.scrollWidth===document.documentElement.clientWidth);
document.body.dataset.checks=flags.join(',');document.body.dataset.testWidth=innerWidth;
document.body.dataset.dimensions=document.documentElement.scrollWidth+':'+document.documentElement.clientWidth;
} catch (error) { document.body.dataset.error=String(error && error.stack || error); }
</script>"""
    page = job_dashboard.render(report).replace("</body>", checks + "</body>").encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        edge = "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
        try:
            for width in (390, 1280):
                with tempfile.TemporaryDirectory(prefix="northstar-layout-check-",
                                                 dir="/mnt/c/Users/ed/AppData/Local/Temp") as profile:
                    win_path = subprocess.check_output(["wslpath", "-w", profile], text=True).strip()
                    result = subprocess.run([
                        edge, "--headless=new", "--disable-gpu", "--disable-extensions",
                        "--disable-background-networking", "--no-first-run", f"--user-data-dir={win_path}",
                        f"--window-size={width},900", "--dump-dom", "--virtual-time-budget=4500",
                        f"http://localhost:{server.server_port}/",
                    ], capture_output=True, text=True, timeout=25, check=True)
                    values = dict(re.findall(r'data-(checks|test-width|dimensions|error)="([^"]+)"', result.stdout))
                    if values.get("checks") != "true,true,true,true,true":
                        raise AssertionError(values)
                    assert (int(values["test-width"]) < 650) == (width == 390), values
                    print(f"Edge {values['test-width']}px: filters, empty state, details, reset, and layout verified.")
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
