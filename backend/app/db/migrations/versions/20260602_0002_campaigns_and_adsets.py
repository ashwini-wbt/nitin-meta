"""normalize campaigns + ad_sets into their own tables

Revision ID: 20260602_0002
Revises: 20260602_0001
Create Date: 2026-06-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20260602_0002"
down_revision: Union[str, None] = "20260602_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "campaigns",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "calendar_setup_id",
            sa.BigInteger(),
            sa.ForeignKey("calendar_setups.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("meta_campaign_id", sa.String(length=64), nullable=False, index=True),
        sa.Column("month_key", sa.String(length=7), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("objective", sa.String(length=64)),
        sa.Column("status", sa.String(length=16)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "calendar_setup_id", "month_key", name="uq_campaign_setup_month"
        ),
    )

    op.create_table(
        "ad_sets",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "campaign_id",
            sa.BigInteger(),
            sa.ForeignKey("campaigns.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("meta_adset_id", sa.String(length=64), nullable=False, index=True),
        sa.Column("date_key", sa.String(length=10), nullable=False, index=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("daily_budget_minor", sa.Integer()),
        sa.Column("optimization_goal", sa.String(length=64)),
        sa.Column("billing_event", sa.String(length=64)),
        sa.Column("status", sa.String(length=16)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "campaign_id", "date_key", name="uq_adset_campaign_date"
        ),
    )


def downgrade() -> None:
    op.drop_table("ad_sets")
    op.drop_table("campaigns")
