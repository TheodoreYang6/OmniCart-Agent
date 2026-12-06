"""Link checkout payments to their originating conversation."""

import sqlalchemy as sa
from alembic import op

revision = "023"
down_revision = "022"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("report_orders", sa.Column("conversation_id", sa.String(64), nullable=True))
    op.create_index("ix_report_orders_conversation_id", "report_orders", ["conversation_id"])


def downgrade():
    op.drop_index("ix_report_orders_conversation_id", table_name="report_orders")
    op.drop_column("report_orders", "conversation_id")
