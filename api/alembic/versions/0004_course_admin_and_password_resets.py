"""Archiving, invite roles and revocation, password reset links.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-22

labs.archived_at / sections.archived_at: archived labs and sections are hidden from students and
take no new work. They are never deleted, because events refer to sections and are append-only.
invites.role: "student", or "professor" for a co-professor invite. Existing invites are students.
invites.revoked_at: a professor took back an unused invite.
enrollments.removed_at: a professor removed the student from the course (the row, the workspace
and the events stay).
runs.test_id / runs.requested_by: for test runs, which test ran and who asked (student or professor).
password_resets: one-time links that set a new password; only the token's SHA-256 is stored.
No stored event changes.
"""
from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'password_resets',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token_hash'),
    )
    with op.batch_alter_table('password_resets', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_password_resets_user_id'), ['user_id'], unique=False)

    with op.batch_alter_table('runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('test_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('requested_by', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_runs_test_id_test_cases', 'test_cases', ['test_id'], ['id'], ondelete='SET NULL')
        batch_op.create_foreign_key('fk_runs_requested_by_users', 'users', ['requested_by'], ['id'])

    with op.batch_alter_table('enrollments', schema=None) as batch_op:
        batch_op.add_column(sa.Column('removed_at', sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table('invites', schema=None) as batch_op:
        batch_op.add_column(sa.Column('role', sa.String(length=20), server_default='student', nullable=False))
        batch_op.add_column(sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table('labs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table('sections', schema=None) as batch_op:
        batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('sections', schema=None) as batch_op:
        batch_op.drop_column('archived_at')

    with op.batch_alter_table('labs', schema=None) as batch_op:
        batch_op.drop_column('archived_at')

    with op.batch_alter_table('invites', schema=None) as batch_op:
        batch_op.drop_column('revoked_at')
        batch_op.drop_column('role')

    with op.batch_alter_table('enrollments', schema=None) as batch_op:
        batch_op.drop_column('removed_at')

    with op.batch_alter_table('runs', schema=None) as batch_op:
        batch_op.drop_constraint('fk_runs_requested_by_users', type_='foreignkey')
        batch_op.drop_constraint('fk_runs_test_id_test_cases', type_='foreignkey')
        batch_op.drop_column('requested_by')
        batch_op.drop_column('test_id')

    with op.batch_alter_table('password_resets', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_password_resets_user_id'))

    op.drop_table('password_resets')
