from we0_agent.common.domain.entities.permission import PermissionRule


def test_permission_rule_accepts_cron_permission() -> None:
    rule = PermissionRule(
        permission="cron",
        pattern="*",
        action="allow",
    )

    assert rule.permission == "cron"
