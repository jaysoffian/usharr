"""Auto-generated migration.

Created: 2026-12-22 02:44:43
"""

depends_on = "0008_add_plex_show_rating_key"


def upgrade(ctx):
    """Apply migration."""
    ctx.add_column("audio_track", {
    'name': 'dynamic_objects',
    'column_type': {
        'kind': 'big_integer'
    },
    'db_type': None,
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
    ctx.drop_column("audio_track", "dynamic_objects")
