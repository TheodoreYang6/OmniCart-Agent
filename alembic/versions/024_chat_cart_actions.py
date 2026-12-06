"""Track committed cart actions for retried chat turns."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "024"
down_revision = "023"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "chat_cart_actions",
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("turn_id", sa.String(32), primary_key=True),
        sa.Column("step", sa.String(16), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("arguments", JSONB(), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
        sa.Column("terminal", sa.Boolean(), nullable=False),
        sa.Column("execution_id", sa.String(32), nullable=False),
    )


def downgrade():
    op.drop_table("chat_cart_actions")
