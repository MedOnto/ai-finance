"""Apply reimbursement enum and column upgrades on an existing MySQL database.

create_all builds missing tables but does not widen an ENUM or add a column
on a table that already exists. Trial MySQL databases therefore need this pass
before the new expense statuses and reconciliation columns can be written.
"""
from sqlalchemy import text

EXPENSE_STATUS = (
    "草稿", "待审批", "组织线审批中", "法人线审批中", "已审批", "已驳回",
    "已核销", "已取消", "核销失败", "已订正",
)
APPROVAL_LINES = ("组织管理线", "法人架构线")
APPROVER_ROLES = ("部门负责人", "中心总经理", "法人财务负责人", "法人或授权人", "战略审核", "财务BP")
APPROVAL_ACTIONS = ("通过", "驳回", "待审批")
CONTROL_TAGS = ("强管控", "中心弱管控", "组合管控", "不管控")

ENUM_COLUMNS = (
    ("expense_report", "status", EXPENSE_STATUS, False),
    ("expense_report", "control_tag", CONTROL_TAGS, True),
    ("approval_record", "approval_line", APPROVAL_LINES, False),
    ("approval_record", "approver_role", APPROVER_ROLES, False),
    ("approval_record", "approval_action", APPROVAL_ACTIONS, False),
)

NEW_COLUMNS = (
    ("contract", "opening_paid_amount", "DECIMAL(15,2) NULL"),
    ("budget_write_off", "voucher_kind", "VARCHAR(24) NULL"),
    ("budget_write_off", "voucher_ref", "VARCHAR(64) NULL"),
    ("pending_item", "due_date", "DATE NULL"),
)


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def mysql_enum_statements() -> list[str]:
    statements = []
    for table, column, values, nullable in ENUM_COLUMNS:
        null_sql = "NULL" if nullable else "NOT NULL"
        choices = ",".join(_quote(value) for value in values)
        statements.append(
            f"ALTER TABLE `{table}` MODIFY COLUMN `{column}` ENUM({choices}) {null_sql}"
        )
    return statements


async def apply_mysql_schema_upgrades(engine) -> None:
    if engine is None or engine.dialect.name != "mysql":
        return
    async with engine.begin() as conn:
        for table, column, definition in NEW_COLUMNS:
            present = await conn.scalar(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = :column"
            ), {"table": table, "column": column})
            if present:
                continue
            table_exists = await conn.scalar(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table"
            ), {"table": table})
            if table_exists:
                await conn.execute(text(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {definition}"))
        for statement in mysql_enum_statements():
            table = statement.split("`")[1]
            table_exists = await conn.scalar(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table"
            ), {"table": table})
            if table_exists:
                await conn.execute(text(statement))
