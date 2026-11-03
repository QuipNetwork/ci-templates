"""Tests for the wiring check."""

from pathlib import Path

import pytest

from dep_gate.cli import main
from dep_gate.models import ConfigError
from dep_gate.wiring import find_unguarded_jobs

FIXTURE = Path(__file__).parent / "fixtures" / "wiring" / "hashsigs-rs.merged.yml"

TAG_RULES = """  rules:
  - if: "$CI_COMMIT_TAG =~ /^v[0-9]+$/"
"""


def test_tag_job_with_needs_unguarded() -> None:
    merged = f"publish:\n  stage: publish\n{TAG_RULES}  needs:\n  - build\n"
    assert find_unguarded_jobs(merged) == ["publish"]


def test_tag_job_with_gate_need_ok() -> None:
    merged = (
        f"publish:\n{TAG_RULES}  needs:\n  - job: dependency-gate\n    optional: true\n  - build\n"
    )
    assert find_unguarded_jobs(merged) == []


def test_flow_style_gate_need_ok() -> None:
    merged = f"publish:\n{TAG_RULES}  needs: [{{job: dependency-gate, optional: true}}, build]\n"
    assert find_unguarded_jobs(merged) == []


def test_flow_style_needs_unguarded() -> None:
    merged = f"publish:\n{TAG_RULES}  needs: [build]\n"
    assert find_unguarded_jobs(merged) == ["publish"]


def test_job_without_needs_ok() -> None:
    merged = (
        "stages:\n- build\n- publish\n"
        f"publish:\n  stage: publish\n{TAG_RULES}  script:\n  - echo hi\n"
    )
    assert find_unguarded_jobs(merged) == []


def test_branch_only_job_ignored() -> None:
    merged = 'test:\n  rules:\n  - if: "$CI_COMMIT_BRANCH"\n  needs:\n  - build\n'
    assert find_unguarded_jobs(merged) == []


def test_only_tags_job_detected() -> None:
    merged = "publish:\n  only:\n  - tags\n  needs:\n  - build\n"
    assert find_unguarded_jobs(merged) == ["publish"]


def test_only_tags_scalar_detected() -> None:
    merged = "publish:\n  only: tags\n  needs: [build]\n"
    assert find_unguarded_jobs(merged) == ["publish"]


def test_hidden_and_gate_jobs_excluded() -> None:
    merged = (
        f'".hidden":\n{TAG_RULES}  needs:\n  - build\n'
        f"dependency-gate:\n{TAG_RULES}  needs:\n  - build\n"
        f"dependency-report:\n{TAG_RULES}  needs:\n  - build\n"
    )
    assert find_unguarded_jobs(merged) == []


def test_needs_text_inside_script_is_not_a_key() -> None:
    merged = (
        f"publish:\n{TAG_RULES}  script:\n  - |\n    needs:\n    - build\n"
        "other:\n  rules:\n  - if: $CI_COMMIT_TAG\n  script:\n  - echo\n"
    )
    assert find_unguarded_jobs(merged) == []


def test_job_names_keep_order_and_colons() -> None:
    merged = f"b:\n{TAG_RULES}  needs: [x]\nrelease:validate:\n{TAG_RULES}  needs: [x]\n"
    assert find_unguarded_jobs(merged) == ["b", "release:validate"]


def test_hashsigs_rs_fixture() -> None:
    # tag-gate and release:validate have no needs, so stage order holds them behind .pre.
    assert find_unguarded_jobs(FIXTURE.read_text()) == [
        "build-package",
        "publish-npm",
        "publish-crates",
        "publish-pypi",
    ]


def test_cli_reports_unguarded(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["wiring", "--merged-yaml", str(FIXTURE)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[:4] == ["build-package", "publish-npm", "publish-crates", "publish-pypi"]
    assert "dependency-gate" in out[-1]
    assert "optional: true" in out[-1]


def test_cli_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "merged.yml"
    path.write_text("build:\n  script:\n  - echo\n")
    assert main(["wiring", "--merged-yaml", str(path)]) == 0
    assert capsys.readouterr().out == "wiring ok\n"


def test_cli_missing_file_exits_2(tmp_path: Path) -> None:
    assert main(["wiring", "--merged-yaml", str(tmp_path / "absent.yml")]) == 2


def test_cli_malformed_input_exits_2(tmp_path: Path) -> None:
    path = tmp_path / "bad.yml"
    path.write_text("\x00\x01 not yaml at all\n")
    assert main(["wiring", "--merged-yaml", str(path)]) == 2


def test_cli_empty_input_exits_2(tmp_path: Path) -> None:
    path = tmp_path / "empty.yml"
    path.write_text("")
    assert main(["wiring", "--merged-yaml", str(path)]) == 2


def test_job_with_needs_and_no_rules_is_unguarded() -> None:
    assert find_unguarded_jobs("publish:\n  stage: publish\n  needs:\n  - build\n") == ["publish"]


def test_bare_when_rule_is_tag_capable() -> None:
    merged = (
        'publish:\n  rules:\n  - if: "$CI_COMMIT_BRANCH"\n  - when: manual\n  needs:\n  - build\n'
    )
    assert find_unguarded_jobs(merged) == ["publish"]


def test_branch_only_rules_ignored() -> None:
    merged = (
        "publish:\n  rules:\n"
        '  - if: $CI_PIPELINE_SOURCE == "merge_request_event"\n'
        '  - if: "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH"\n'
        "  needs:\n  - build\n"
    )
    assert find_unguarded_jobs(merged) == []


def test_multiline_rule_with_branch_if_ignored() -> None:
    merged = (
        'publish:\n  rules:\n  - if: "$CI_COMMIT_BRANCH"\n    when: manual\n  needs:\n  - build\n'
    )
    assert find_unguarded_jobs(merged) == []


def test_only_regex_ref_detected() -> None:
    merged = "publish:\n  only:\n  - /^v.*/\n  needs:\n  - build\n"
    assert find_unguarded_jobs(merged) == ["publish"]


def test_only_branches_ignored() -> None:
    merged = "publish:\n  only:\n  - branches\n  - merge_requests\n  needs:\n  - build\n"
    assert find_unguarded_jobs(merged) == []


def test_unparsed_shape_exits_2(tmp_path: Path) -> None:
    path = tmp_path / "odd.yml"
    path.write_text("publish:\n    needs:\n        - build\n")
    # Four-space indent is not a property line, so no job yields a property.
    with pytest.raises(ConfigError, match="no job properties found"):
        find_unguarded_jobs(path.read_text())
    assert main(["wiring", "--merged-yaml", str(path)]) == 2


def test_schedule_only_rules_ignored() -> None:
    merged = 'nightly:\n  rules:\n  - if: $CI_PIPELINE_SOURCE == "schedule"\n  needs:\n  - build\n'
    assert find_unguarded_jobs(merged) == []


def test_only_schedules_ignored() -> None:
    merged = "nightly:\n  only:\n  - schedules\n  needs:\n  - build\n"
    assert find_unguarded_jobs(merged) == []


def test_schedule_or_tag_rule_detected() -> None:
    merged = (
        "publish:\n  rules:\n"
        '  - if: $CI_PIPELINE_SOURCE == "schedule" || $CI_COMMIT_TAG\n'
        "  needs:\n  - build\n"
    )
    assert find_unguarded_jobs(merged) == ["publish"]


def test_schedule_or_other_condition_detected() -> None:
    merged = (
        "publish:\n  rules:\n"
        '  - if: $CI_PIPELINE_SOURCE == "schedule" || $RELEASE == "true"\n'
        "  needs:\n  - build\n"
    )
    assert find_unguarded_jobs(merged) == ["publish"]


def test_schedule_rule_and_bare_rule_detected() -> None:
    merged = (
        "publish:\n  rules:\n"
        '  - if: $CI_PIPELINE_SOURCE == "schedule"\n'
        "  - when: manual\n"
        "  needs:\n  - build\n"
    )
    assert find_unguarded_jobs(merged) == ["publish"]


def test_branch_equals_null_is_tag_capable() -> None:
    merged = 'publish:\n  rules:\n  - if: "$CI_COMMIT_BRANCH == null"\n  needs:\n  - build\n'
    assert find_unguarded_jobs(merged) == ["publish"]


@pytest.mark.parametrize(
    "expression",
    [
        '$CI_COMMIT_BRANCH == ""',
        '$CI_COMMIT_BRANCH != "main"',
        "$CI_COMMIT_BRANCH !~ /^dev/",
        '$CI_MERGE_REQUEST_IID == null || $CI_COMMIT_BRANCH == "main"',
        '$CI_COMMIT_BRANCH == "main" || $FORCE == "1"',
        '($CI_COMMIT_BRANCH == "main" || $CI_COMMIT_TAG) && $X',
        '$CI_PIPELINE_SOURCE == "push"',
    ],
)
def test_expression_that_can_be_true_on_a_tag_is_flagged(expression: str) -> None:
    merged = f"publish:\n  rules:\n  - if: '{expression}'\n  needs:\n  - build\n"
    assert find_unguarded_jobs(merged) == ["publish"]


@pytest.mark.parametrize(
    "expression",
    [
        "$CI_COMMIT_BRANCH",
        '$CI_COMMIT_BRANCH == "main"',
        "$CI_COMMIT_BRANCH =~ /^release/",
        '"main" == $CI_COMMIT_BRANCH',
        "$CI_MERGE_REQUEST_IID",
        '$CI_PIPELINE_SOURCE == "merge_request_event"',
        '$CI_PIPELINE_SOURCE == "schedule"',
        '$CI_COMMIT_BRANCH == "main" || $CI_MERGE_REQUEST_IID',
        '$FORCE == "1" && $CI_COMMIT_BRANCH == "main"',
        '$CI_COMMIT_BRANCH && $CI_COMMIT_BRANCH != "x"',
    ],
)
def test_expression_limited_to_branch_mr_or_schedule_is_ignored(expression: str) -> None:
    merged = f"publish:\n  rules:\n  - if: '{expression}'\n  needs:\n  - build\n"
    assert find_unguarded_jobs(merged) == []


def test_same_stage_job_without_needs_is_unguarded() -> None:
    merged = (
        'stages:\n- ".pre"\n- check\n- build\n- ".post"\n'
        "dependency-gate:\n  stage: check\n  script:\n  - gate\n"
        f"publish:\n  stage: check\n{TAG_RULES}  script:\n  - echo\n"
        f"other:\n  stage: build\n{TAG_RULES}  script:\n  - echo\n"
    )
    assert find_unguarded_jobs(merged) == ["publish"]


def test_default_gate_stage_is_pre() -> None:
    merged = f"early:\n  stage: .pre\n{TAG_RULES}  script:\n  - echo\n"
    assert find_unguarded_jobs(merged) == ["early"]


def test_same_stage_job_that_needs_the_gate_is_ok() -> None:
    merged = (
        "dependency-gate:\n  stage: .pre\n  script:\n  - gate\n"
        f"early:\n  stage: .pre\n{TAG_RULES}  needs:\n  - dependency-gate\n"
    )
    assert find_unguarded_jobs(merged) == []


def test_same_stage_branch_only_job_is_ignored() -> None:
    merged = 'early:\n  stage: .pre\n  rules:\n  - if: "$CI_COMMIT_BRANCH"\n'
    assert find_unguarded_jobs(merged) == []


def test_job_without_stage_is_in_test_stage() -> None:
    merged = (
        "dependency-gate:\n  stage: test\n  script:\n  - gate\n"
        f"publish:\n{TAG_RULES}  script:\n  - echo\n"
    )
    assert find_unguarded_jobs(merged) == ["publish"]


def test_gate_without_stage_is_in_test_stage() -> None:
    merged = (
        "dependency-gate:\n  script:\n  - gate\n"
        f"publish:\n  stage: test\n{TAG_RULES}  script:\n  - echo\n"
        f"unstaged:\n{TAG_RULES}  script:\n  - echo\n"
        f"later:\n  stage: deploy\n{TAG_RULES}  script:\n  - echo\n"
    )
    assert find_unguarded_jobs(merged) == ["publish", "unstaged"]


def test_job_in_earlier_default_stage_is_unguarded() -> None:
    merged = (
        "dependency-gate:\n  script:\n  - gate\n"
        f"early:\n  stage: .pre\n{TAG_RULES}  script:\n  - echo\n"
        f"compile:\n  stage: build\n{TAG_RULES}  script:\n  - echo\n"
        f"late:\n  stage: .post\n{TAG_RULES}  script:\n  - echo\n"
    )
    assert find_unguarded_jobs(merged) == ["early", "compile"]


def test_declared_stage_order_is_used() -> None:
    merged = (
        'stages:\n- ".pre"\n- test\n- package\n- publish\n- ".post"\n'
        "dependency-gate:\n  stage: package\n  script:\n  - gate\n"
        f"unit:\n  stage: test\n{TAG_RULES}  script:\n  - echo\n"
        f"release:\n  stage: publish\n{TAG_RULES}  script:\n  - echo\n"
    )
    assert find_unguarded_jobs(merged) == ["unit"]


def test_job_in_undeclared_stage_is_unguarded() -> None:
    merged = (
        "dependency-gate:\n  stage: .pre\n  script:\n  - gate\n"
        f"odd:\n  stage: nowhere\n{TAG_RULES}  script:\n  - echo\n"
    )
    assert find_unguarded_jobs(merged) == ["odd"]


def test_when_never_rules_cannot_start_a_job() -> None:
    merged = (
        "guard:\n  stage: test\n  needs: []\n  rules:\n"
        '  - if: $CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "main"\n    when: always\n'
        "  - when: never\n"
        "skip:\n  needs:\n  - build\n  rules:\n"
        '  - if: "$TOKEN == null"\n    when: never\n'
        '  - if: "$CI_COMMIT_BRANCH"\n'
    )
    assert find_unguarded_jobs(merged) == []


def test_job_with_only_when_never_rules_never_runs() -> None:
    merged = "odd:\n  needs:\n  - build\n  rules:\n  - when: never\n"
    assert find_unguarded_jobs(merged) == []


def test_nested_rule_list_is_read_in_full() -> None:
    merged = (
        "publish:\n  needs:\n  - build\n  rules:\n"
        '  - - if: "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH"\n'
        '    - if: "$CI_COMMIT_TAG"\n'
        "branchy:\n  needs:\n  - build\n  rules:\n"
        '  - - if: "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH"\n'
        '    - if: $CI_PIPELINE_SOURCE == "schedule"\n'
    )
    assert find_unguarded_jobs(merged) == ["publish"]


def test_when_never_under_another_key_does_not_hide_a_rule() -> None:
    merged = (
        "publish:\n  needs:\n  - build\n  rules:\n"
        '  - if: "$CI_COMMIT_TAG"\n    variables:\n      when: never\n    when: on_success\n'
    )
    assert find_unguarded_jobs(merged) == ["publish"]
