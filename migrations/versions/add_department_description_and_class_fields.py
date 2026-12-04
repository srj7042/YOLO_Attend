'''
Migration script to add new columns and constraints introduced in the dynamic department/class feature.
'''  

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'add_department_description_and_class_fields'
down_revision = None  # set to the previous revision if known, else None for standalone
branch_labels = None
depends_on = None

def upgrade():
    # Departments: add description column (nullable) and keep existing status column if not present
    with op.batch_alter_table('departments') as batch_op:
        batch_op.add_column(sa.Column('description', sa.Text(), nullable=True))
        # status column already exists in earlier schema; ensure it's present
        # batch_op.add_column(sa.Column('status', sa.String(length=20), nullable=True))

    # Classes: add new columns
    with op.batch_alter_table('classes') as batch_op:
        batch_op.add_column(sa.Column('class_code', sa.String(length=20), nullable=True, unique=True))
        batch_op.add_column(sa.Column('academic_year', sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column('status', sa.String(length=20), nullable=True, server_default='active'))
        # add unique constraint on (department_id, year)
        batch_op.create_unique_constraint('uq_department_year', ['department_id', 'year'])

def downgrade():
    # Reverse operations
    with op.batch_alter_table('classes') as batch_op:
        batch_op.drop_constraint('uq_department_year', type_='unique')
        batch_op.drop_column('status')
        batch_op.drop_column('academic_year')
        batch_op.drop_column('class_code')

    with op.batch_alter_table('departments') as batch_op:
        batch_op.drop_column('description')
        # batch_op.drop_column('status')
