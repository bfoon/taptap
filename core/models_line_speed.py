"""Which internet line is a router's main one — chosen by the owner or by TapTap (core/line_speed.py)."""
from django.contrib.auth.models import User
from django.db import models


class LineChoice(models.Model):
    MODES = [('manual', 'I choose'), ('auto', 'Automatic: the fastest working line')]
    router = models.OneToOneField('core.Router', on_delete=models.CASCADE, related_name='line_choice')
    mode = models.CharField(max_length=10, choices=MODES, default='manual')
    line = models.CharField(max_length=64, blank=True, help_text='Interface of the main line TapTap last set')
    retest_hours = models.PositiveSmallIntegerField(default=0, help_text='Automatic: test the lines again every N hours (0 = only when asked)')
    changed_at = models.DateTimeField(null=True, blank=True)
    changed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    auto_checked_at = models.DateTimeField(null=True, blank=True)
    last_note = models.CharField(max_length=300, blank=True, help_text='What TapTap last did or why it did not')
    history = models.JSONField(default=list, blank=True, help_text='The last main-line changes: [{at, line, label, mode, by, why}]')

    def __str__(self):
        return f'{self.router} — {self.mode} {self.line}'
