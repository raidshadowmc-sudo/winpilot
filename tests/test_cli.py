"""CLI smoke tests for winpilot."""

from click.testing import CliRunner

from winpilot.cli import main


def test_cli_doctor_and_dry_run(tmp_path) -> None:
    runner = CliRunner()
    res_doc = runner.invoke(main, ["doctor"])
    assert res_doc.exit_code == 0
    assert "platform" in res_doc.output

    wf = tmp_path / "flow.yaml"
    wf.write_text(
        "\n".join(
            [
                "name: CLI Dry Run",
                "steps:",
                "  - name: Send Enter",
                "    action: hotkey",
                "    params:",
                "      keys: [enter]",
            ]
        ),
        encoding="utf-8",
    )
    res_run = runner.invoke(main, ["run", str(wf), "--dry-run"])
    assert res_run.exit_code == 0
    assert '"success": true' in res_run.output
