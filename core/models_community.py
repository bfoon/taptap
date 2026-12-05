"""TapTap Community — owners, agents, resellers, their teams and TapTap talk to each other (core/community.py)."""
from django.contrib.auth.models import User
from django.db import models
from django.db.models import Q


class CommunitySpace(models.Model):
    """A room of the community: TapTap news, routers, selling, the Market, ideas…"""
    slug = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=60)
    emoji = models.CharField(max_length=8, default='💬')
    color = models.CharField(max_length=9, default='#1769e0')
    about = models.CharField(max_length=200, blank=True)
    staff_only = models.BooleanField(default=False, help_text='Only TapTap posts here (news); everyone can reply')
    position = models.PositiveSmallIntegerField(default=10)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position', 'pk']

    def __str__(self):
        return f'{self.emoji} {self.name}'


class CommunityMember(models.Model):
    """A person's community profile: points, level, what they want to hear about."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='community')
    show_business = models.BooleanField(default=True, help_text='Show my business name next to my name')
    bio = models.CharField(max_length=160, blank=True)
    points = models.IntegerField(default=0)
    posts = models.PositiveIntegerField(default=0)
    replies = models.PositiveIntegerField(default=0)
    solved = models.PositiveIntegerField(default=0, help_text='Answers marked as the solution')
    reactions_got = models.PositiveIntegerField(default=0)
    notify_replies = models.BooleanField(default=True)
    notify_announce = models.BooleanField(default=True)
    notify_digest = models.BooleanField(default=True)
    muted_until = models.DateTimeField(null=True, blank=True, help_text='TapTap paused this person’s posting until then')
    last_seen_at = models.DateTimeField(null=True, blank=True)
    nudged_at = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)


class CommunityPost(models.Model):
    KINDS = [('post', 'Post'), ('question', 'Question'), ('tip', 'Tip'), ('poll', 'Poll'), ('idea', 'Idea'), ('win', 'Win'),
             ('announce', 'Announcement')]
    IDEA = [('', '—'), ('review', 'Under review'), ('planned', 'Planned'), ('doing', 'In progress'), ('done', 'Done'), ('declined', 'Not now')]
    space = models.ForeignKey(CommunitySpace, on_delete=models.PROTECT, related_name='posts')
    author = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='community_posts')
    business = models.ForeignKey('core.Business', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    role = models.CharField(max_length=40, blank=True, help_text='Owner, Agent, Reseller, a team role or TapTap team — when posted')
    kind = models.CharField(max_length=10, choices=KINDS, default='post')
    title = models.CharField(max_length=140, blank=True)
    body = models.TextField(max_length=6000, blank=True)
    mentions = models.JSONField(default=list, blank=True)
    options = models.JSONField(default=list, blank=True, help_text='Poll choices')
    closes_at = models.DateTimeField(null=True, blank=True, help_text='Poll closes')
    idea_status = models.CharField(max_length=10, choices=IDEA, blank=True, default='')
    pinned_until = models.DateTimeField(null=True, blank=True)
    locked = models.BooleanField(default=False)
    hidden = models.BooleanField(default=False, help_text='Hidden by TapTap or by reports, waiting for review')
    hidden_reason = models.CharField(max_length=120, blank=True)
    answer = models.ForeignKey('CommunityReply', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    answered_at = models.DateTimeField(null=True, blank=True)
    reactions = models.JSONField(default=dict, blank=True, help_text='{emoji: count}')
    reaction_count = models.PositiveIntegerField(default=0)
    reply_count = models.PositiveIntegerField(default=0)
    view_count = models.PositiveIntegerField(default=0)
    last_activity_at = models.DateTimeField(db_index=True)
    edited_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=['space', 'last_activity_at'], name='cm_space_act'),
                   models.Index(fields=['kind', 'created_at'], name='cm_kind_new')]


class CommunityReply(models.Model):
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, related_name='replies')
    author = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='community_replies')
    business = models.ForeignKey('core.Business', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    role = models.CharField(max_length=40, blank=True)
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='+', help_text='The reply it answers (quoted)')
    body = models.TextField(max_length=4000)
    mentions = models.JSONField(default=list, blank=True)
    reactions = models.JSONField(default=dict, blank=True)
    reaction_count = models.PositiveIntegerField(default=0)
    hidden = models.BooleanField(default=False)
    hidden_reason = models.CharField(max_length=120, blank=True)
    edited_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['created_at', 'pk']


class CommunityReaction(models.Model):
    """One reaction per person per post or reply (choosing another emoji replaces it)."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, null=True, blank=True, related_name='reaction_rows')
    reply = models.ForeignKey(CommunityReply, on_delete=models.CASCADE, null=True, blank=True, related_name='reaction_rows')
    emoji = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'post'], condition=Q(reply__isnull=True), name='cm_react_post_once'),
            models.UniqueConstraint(fields=['user', 'reply'], condition=Q(reply__isnull=False), name='cm_react_reply_once'),
        ]


class CommunityVote(models.Model):
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, related_name='votes')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    option = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['post', 'user'], name='cm_vote_once')]


class CommunityFollow(models.Model):
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, related_name='follows')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='community_follows')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['post', 'user'], name='cm_follow_once')]


class CommunityNotice(models.Model):
    """What a person is told: a reply to them, a mention, their answer chosen, reactions, an idea planned, news."""
    KINDS = [('reply', 'Reply'), ('mention', 'Mention'), ('answer', 'Answer chosen'), ('react', 'Reactions'), ('idea', 'Idea'),
             ('announce', 'TapTap news'), ('follow', 'Followed post'), ('mod', 'TapTap team')]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='community_notices')
    kind = models.CharField(max_length=10, choices=KINDS)
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    reply = models.ForeignKey(CommunityReply, on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    count = models.PositiveSmallIntegerField(default=1)
    text = models.CharField(max_length=200)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=['user', 'read_at'], name='cm_notice_unread')]
        ordering = ['-created_at', '-pk']


class CommunityImage(models.Model):
    """A photo in a post or reply — re-encoded by TapTap (JPEG, at most 1600 px, no hidden data)."""
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, null=True, blank=True, related_name='images')
    reply = models.ForeignKey(CommunityReply, on_delete=models.CASCADE, null=True, blank=True, related_name='images')
    uploader = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    data = models.BinaryField()
    mime = models.CharField(max_length=20, default='image/jpeg')
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    size = models.PositiveIntegerField(default=0)
    position = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position', 'pk']


class CommunityReport(models.Model):
    REASONS = [('spam', 'Spam or selling in the wrong place'), ('rude', 'Rude or hurtful'), ('scam', 'Looks like a scam'),
               ('wrong', 'Wrong or dangerous advice'), ('other', 'Something else')]
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, null=True, blank=True, related_name='reports')
    reply = models.ForeignKey(CommunityReply, on_delete=models.CASCADE, null=True, blank=True, related_name='reports')
    reporter = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    reason = models.CharField(max_length=10, choices=REASONS, default='other')
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    outcome = models.CharField(max_length=20, blank=True)
