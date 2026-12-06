"""Add the one-cent digital payment trial to the catalog."""

import sqlalchemy as sa
from alembic import op

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None
_PENDING_INDEX = "ix_cart_payment_pending_user"
_PENDING = "kind = 'cart' AND status = 'pending' AND NOT cancel_requested"


def upgrade():
    op.drop_index(_PENDING_INDEX, table_name="report_orders")
    op.create_index(
        _PENDING_INDEX, "report_orders", ["user_id", "environment"], unique=True,
        postgresql_where=sa.text(_PENDING),
    )
    op.execute(sa.text("""
        INSERT INTO products (
            product_id, title, brand, category, sub_category, base_price, skus,
            avg_rating, review_count, positive_count, created_at, updated_at
        ) VALUES (
            'omi-payment-trial', '欧米支付体验凭证', '欧米', '数字服务', '支付体验', 0.01,
            '[]'::jsonb, 0, 0, 0, now(), now()
        ) ON CONFLICT (product_id) DO NOTHING
    """))


def downgrade():
    op.execute(sa.text("DELETE FROM products WHERE product_id = 'omi-payment-trial'"))
    op.drop_index(_PENDING_INDEX, table_name="report_orders")
    op.create_index(
        _PENDING_INDEX, "report_orders", ["user_id"], unique=True,
        postgresql_where=sa.text(_PENDING),
    )
