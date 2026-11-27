"""Password reset links remember the course they were made in.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-22

password_resets.course_id: the course whose professor made the link, null for links made with the
admin CLI. Opening or using the link checks again that the user is still only a student there and
the professor still a professor there. Older links get null and are treated like CLI links only
if created_by is null too; a professor's older link without a course stops working.
No stored event changes.
"""
from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('password_resets', schema=None) as batch_op:
        batch_op.add_column(sa.Column('course_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_password_resets_course_id_courses', 'courses', ['course_id'], ['id'])


def downgrade() -> None:
    with op.batch_alter_table('password_resets', schema=None) as batch_op:
        batch_op.drop_constraint('fk_password_resets_course_id_courses', type_='foreignkey')
        batch_op.drop_column('course_id')
