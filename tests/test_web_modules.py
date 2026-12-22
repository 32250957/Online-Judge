"""Keep domain helpers importable without starting the web app, including after upgrades."""
import ast
from pathlib import Path
import subprocess


def test_extracted_modules_and_web_upgrade():
    root = Path(__file__).resolve().parents[1]
    script = (root / "deploy/update-web-ops.sh").read_text()
    files = script.split("web_files=(", 1)[1].split("\n)", 1)[0]
    paths = subprocess.check_output(
        ["bash", "-c", 'set -f; printf "%s\\n" ' + files.replace("\n", " ")], text=True
    ).splitlines()
    for path in paths:
        assert (root / path).is_file(), path
    for name in ("visitors accounts profiles calendar_kst problem_data contest_scores contests "
                 "permissions practice_board notifications grading event_ops class_actions assessment status_board").split():
        path = f"app/{name}.py"
        assert path in paths
        for node in ast.walk(ast.parse((root / path).read_text())):
            if isinstance(node, ast.ImportFrom):
                assert node.module != "app.main", path
                if node.module in ("app", None):
                    assert all(n.name != "main" for n in node.names), path
            if isinstance(node, ast.Import):
                assert all(n.name != "app.main" for n in node.names), path
