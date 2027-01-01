"""F-10: an Android projection binary is not the Android App test suite."""

from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from scripts import android

ROOT = Path(__file__).resolve().parents[2]


def test_ci_runs_app_tests_in_required_job() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/check.yml").read_text())["jobs"]
    steps = jobs["android"]["steps"]
    commands = [step.get("run") for step in steps]
    assert "make check-android" in commands
    assert "make check-android-app" in commands
    assert "android" in jobs["gate"]["needs"]
    assert not any(step.get("continue-on-error") for step in steps)


def test_cold_cache_does_not_invoke_a_wrapper_or_silently_drop_checks(tmp_path: Path) -> None:
    env = {"GRADLE_USER_HOME": str(tmp_path)}
    with pytest.raises(SystemExit, match="check-android-app"):
        android.offline_gradle(env)
    path = tmp_path / "wrapper/dists/gradle-8.13-bin/digest/gradle-8.13/bin/gradle"
    path.parent.mkdir(parents=True)
    path.touch()
    with pytest.raises(SystemExit):
        android.offline_gradle(env)
    (path.parents[2] / "gradle-8.13-bin.zip.ok").touch()
    assert android.offline_gradle(env) == path


def test_android_result_is_nonempty_and_rejects_silent_skips(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="missing_android_tests"):
        android.test_evidence(tmp_path)
    for name in sorted(android.REQUIRED):
        (tmp_path / f"TEST-{name}.xml").write_text(
            f'<testsuite name="hestia.android.{name}" tests="1" failures="0" errors="0" skipped="0">'
            f'<testcase classname="hestia.android.{name}" name="example"></testcase></testsuite>'
        )
    baseline = android.test_evidence(tmp_path)
    assert {
        "HandoffSnapshotTest",
        "LanClientTest",
        "PairingFlowTest",
        "ReconciliationTest",
    } <= android.REQUIRED
    assert f"{len(android.REQUIRED)} JVM tests passed" in baseline
    business = tmp_path / "TEST-ReconciliationTest.xml"
    evidence = business.read_text()
    business.unlink()
    with pytest.raises(ValueError, match="missing_android_tests"):
        android.test_evidence(tmp_path)
    business.write_text(evidence)
    path = tmp_path / "TEST-HandoffSnapshotTest.xml"
    previous = {path: android.report_stamp(path)}
    with pytest.raises(ValueError, match="stale_android_result"):
        android.test_evidence(tmp_path, previous)
    source = path.read_text()
    path.write_text(source.replace("example", "other"))
    assert android.test_evidence(tmp_path) != baseline
    duplicate = tmp_path / "TEST-same-class.xml"
    duplicate.write_text(source)
    with pytest.raises(ValueError, match="invalid_android_result"):
        android.test_evidence(tmp_path)
    duplicate.unlink()
    for invalid in (
        source.replace('skipped="0"', 'skipped="1"'),
        source.replace("</testcase>", "<skipped/></testcase>"),
        source.replace('tests="1"', 'tests="0"'),
    ):
        path.write_text(invalid)
        with pytest.raises(ValueError):
            android.test_evidence(tmp_path)
