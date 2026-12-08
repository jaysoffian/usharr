"""Auto-generated migration.

Created: 2026-12-07 21:58:07
"""

depends_on = "0006_add_plex_poster_style"


def upgrade(ctx):
    """Apply migration."""
    ctx.add_column("video_file", {
    'name': 'source',
    'column_type': {
        'kind': 'text'
    },
    'db_type': 'TEXT',
    'nullable': True,
    'primary_key': False,
    'unique': False,
    'default': None,
    'auto_increment': False,
    'max_length': None,
    'max_digits': None,
    'decimal_places': None
})


def downgrade(ctx):
    """Revert migration."""
    ctx.drop_column("video_file", "source")
