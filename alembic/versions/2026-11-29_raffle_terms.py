"""Record the JCA rules accepted with each new registration."""

import sqlalchemy as sa

from alembic import op

revision = "20261129_raffle_terms"
down_revision = "20261128_team_mlh"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("raffle_entry", sa.Column("accepted_terms_version", sa.String(80)))
    op.add_column(
        "raffle_entry", sa.Column("terms_accepted_at", sa.DateTime(timezone=True))
    )


def downgrade():
    op.drop_column("raffle_entry", "terms_accepted_at")
    op.drop_column("raffle_entry", "accepted_terms_version")
