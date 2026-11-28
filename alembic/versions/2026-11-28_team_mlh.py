"""Record whether a team also takes the MLH challenge."""

import sqlalchemy as sa

from alembic import op

revision = "20261128_team_mlh"
down_revision = "20261128_raffles"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "event_challenge_vote",
        sa.Column("mlh", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    op.drop_column("event_challenge_vote", "mlh")
