"""initial schema: meta_users, oauth_sessions, calendar_setups, ad_uploads

Revision ID: 20260602_0001
Revises:
Create Date: 2026-06-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260602_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "meta_users",
        sa.Column("user_id", sa.String(length=64), primary_key=True),
        sa.Column("user_name", sa.String(length=255)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )

    op.create_table(
        "oauth_sessions",
        sa.Column("session_id", sa.String(length=64), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(length=64),
            sa.ForeignKey("meta_users.user_id", ondelete="SET NULL"),
            index=True,
        ),
        sa.Column("access_token", sa.Text()),
        sa.Column("token_expires_at", sa.DateTime(timezone=True)),
        sa.Column("oauth_state", sa.String(length=64), index=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )

    op.create_table(
        "calendar_setups",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.String(length=64),
            sa.ForeignKey("meta_users.user_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("ad_account_id", sa.String(length=64), nullable=False, index=True),
        sa.Column("page_id", sa.String(length=64)),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("progress_done", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "by_month",
            JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "by_date",
            JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "user_id", "ad_account_id", "year", name="uq_setup_user_acct_year"
        ),
    )

    op.create_table(
        "ad_uploads",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.String(length=64),
            sa.ForeignKey("meta_users.user_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("ad_account_id", sa.String(length=64), index=True),
        sa.Column("ad_name", sa.String(length=255), nullable=False),
        sa.Column("date", sa.String(length=10)),
        sa.Column("product", sa.String(length=255)),
        sa.Column("format", sa.String(length=32)),
        sa.Column("source", sa.String(length=255)),
        sa.Column("primary_text", sa.Text()),
        sa.Column("headline", sa.Text()),
        sa.Column("landing_page_url", sa.Text()),
        sa.Column("file_drive_link", sa.Text()),
        sa.Column("live_status", sa.String(length=16)),
        sa.Column("campaign_id", sa.String(length=64)),
        sa.Column("adset_id", sa.String(length=64)),
        sa.Column("ad_id", sa.String(length=64)),
        sa.Column(
            "uploaded_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("ad_uploads")
    op.drop_table("calendar_setups")
    op.drop_table("oauth_sessions")
    op.drop_table("meta_users")
