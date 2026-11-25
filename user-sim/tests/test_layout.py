"""What LifePack fixes about where a task's parts are, and the names it takes."""

import shutil
from pathlib import Path

import pytest

from pale_user import FormatError, Simulator, load_task
from pale_user.layout import Layout
from pale_user.schema import DOMAINS
from pale_user.selftest import run_cases

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "user-sim" / "examples" / "user-side" / "family-dinner"  # LifePack, the user's side only
DRAFT = ROOT / "fixtures" / "draft-layout" / "family-dinner"


def test_the_users_own_cases_are_with_the_tests_in_lifepack():
    # They are the author's tests of the user's side, which the simulated user does not read.
    assert Layout.of(EXAMPLE).name("selftest") == "tests/user-selftest.yaml"
    assert Layout.of(DRAFT).name("selftest") == "context/user/selftest.yaml"
    assert not (EXAMPLE / "context" / "user" / "selftest.yaml").exists()
    for root in (EXAMPLE, DRAFT):
        task = load_task(root)
        reports = run_cases(task, Simulator(task))
        assert reports and all(report.passed for report in reports)


def _with_domains(tmp_path, lines):
    root = tmp_path / "task"
    shutil.copytree(EXAMPLE, root)
    toml = root / "task.toml"
    text = "\n".join(line for line in toml.read_text().splitlines()
                     if not line.startswith(("primary_domain", "secondary_domains")))
    toml.write_text(text.replace("[metadata.pale]", "[metadata.pale]\n" + lines))
    return root


def test_domains_are_the_projects_names(tmp_path):
    assert len(DOMAINS) == 15 and "Food & dining" in DOMAINS
    load_task(_with_domains(tmp_path / "a", 'primary_domain = "Food & dining"\nsecondary_domains = ["Social & communities"]'))


@pytest.mark.parametrize("lines, problem", [
    ('primary_domain = "Home & family"', "primary_domain 'Home & family' is not one of the project's domain names"),
    ('primary_domain = "Food & dining"\nsecondary_domains = ["Family"]', "secondary_domains: 'Family' is not one"),
    ('primary_domain = "Food & dining"\nsecondary_domains = ["Food & dining"]', "'Food & dining' is the primary domain"),
    ('primary_domain = "Food & dining"\nsecondary_domains = "Travel & commuting"', "secondary_domains is a list"),
])
def test_a_domain_that_is_not_the_projects_is_refused(tmp_path, lines, problem):
    with pytest.raises(FormatError) as failure:
        load_task(_with_domains(tmp_path, lines))
    assert problem in str(failure.value)
