"""Auto-generated migration.

Created: 2026-12-09 00:47:46
"""

depends_on = "0007_add_video_file_source"


def upgrade(ctx):
    """Apply migration."""
    ctx.add_column("plex_item", {
    'name': 'show_rating_key',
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
    ctx.drop_column("plex_item", "show_rating_key")
