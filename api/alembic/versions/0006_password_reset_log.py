"""Every password reset of an account, kept per user.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-22

password_reset_log: one row per reset link made or used and per admin reset with the CLI. A
workspace created later copies the user's whole list into its workspace_created payload
("password_resets"), so a lab opened after a reset still shows it. The app role may only INSERT
and SELECT here (alembic/env.py APPEND_ONLY_TABLES). No stored event changes.
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'password_reset_log',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('stage', sa.String(length=20), nullable=False),
        sa.Column('by_role', sa.String(length=20), nullable=False),
        sa.Column('by_user_id', sa.Integer(), nullable=True),
        sa.Column('course_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['by_user_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['course_id'], ['courses.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('password_reset_log', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_password_reset_log_user_id'), ['user_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('password_reset_log', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_password_reset_log_user_id'))
    op.drop_table('password_reset_log')
