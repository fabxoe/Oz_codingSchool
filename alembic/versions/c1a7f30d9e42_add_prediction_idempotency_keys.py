"""add prediction idempotency keys

Revision ID: c1a7f30d9e42
Revises: 7b1c9e42f008
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c1a7f30d9e42"
down_revision: Union[str, Sequence[str], None] = "7b1c9e42f008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "ai_analysis_results",
        sa.Column("xray_image_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "ai_analysis_results",
        sa.Column("job_id", sa.String(length=32), nullable=True),
    )
    op.execute(
        """
        UPDATE ai_analysis_results AS result
        JOIN (
            SELECT record_id, MAX(id) AS xray_image_id
            FROM xray_images
            GROUP BY record_id
        ) AS latest ON latest.record_id = result.record_id
        SET result.xray_image_id = latest.xray_image_id
        """
    )
    op.execute(
        """
        DELETE older
        FROM ai_analysis_results AS older
        JOIN ai_analysis_results AS newer
          ON older.xray_image_id = newer.xray_image_id
         AND older.ai_model = newer.ai_model
         AND older.id < newer.id
        WHERE older.xray_image_id IS NOT NULL
        """
    )
    op.create_foreign_key(
        "fk_ai_result_xray_image",
        "ai_analysis_results",
        "xray_images",
        ["xray_image_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_unique_constraint(
        "uq_ai_result_xray_model",
        "ai_analysis_results",
        ["xray_image_id", "ai_model"],
    )
    op.create_unique_constraint(
        "uq_ai_result_job_id",
        "ai_analysis_results",
        ["job_id"],
    )
    op.create_index(
        "ix_ai_analysis_results_xray_image_id",
        "ai_analysis_results",
        ["xray_image_id"],
    )
    op.create_index(
        "ix_ai_analysis_results_job_id",
        "ai_analysis_results",
        ["job_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_ai_analysis_results_job_id", table_name="ai_analysis_results"
    )
    op.drop_index(
        "ix_ai_analysis_results_xray_image_id",
        table_name="ai_analysis_results",
    )
    op.drop_constraint(
        "uq_ai_result_job_id", "ai_analysis_results", type_="unique"
    )
    op.drop_constraint(
        "uq_ai_result_xray_model", "ai_analysis_results", type_="unique"
    )
    op.drop_constraint(
        "fk_ai_result_xray_image", "ai_analysis_results", type_="foreignkey"
    )
    op.drop_column("ai_analysis_results", "job_id")
    op.drop_column("ai_analysis_results", "xray_image_id")
