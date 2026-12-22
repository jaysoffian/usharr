"""Auto-generated migration.

Created: 2026-12-22 02:52:21
"""

depends_on = "0009_add_audio_track_dynamic_objects"


def upgrade(ctx):
    """Apply migration."""
    ctx.add_column("mediainfo", {
    'name': 'video_frame_rate_mode',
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
    ctx.drop_column("mediainfo", "video_frame_rate_mode")
