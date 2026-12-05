# TapTap Community — owners, agents, resellers and TapTap, in one place

**Server: one migration (`0148_community`, also creates the 8 spaces), one Celery beat entry, no new settings.
Phone app: 1.12.0 (build 14).**

```bash
python manage.py migrate core            # 0148: the community tables + the spaces
# restart web + celery worker + celery beat (core.tasks.community_tick, hourly — it only acts on Monday mornings)
```

Do **not** run `makemigrations`: it would also write the old, unrelated `memberpaymentintent` / `memberportalevent`
choices drift that existed before this change.

## Who

Everyone signed in to TapTap: Wi-Fi owners and every team role (admin, finance, voucher creator…), agents and
resellers (their portal has a Community link too), TapTap superusers and support agents ("TapTap team"). It stays open
when a subscription has run out — that is where people ask for help. One profile per person (not per business);
names are never e-mail addresses (full name, else the owner name of their business).

## What

* **Sidebar › Community** (with a red count of what is new for you), and a **Community card on the Overview** (and on
  the agent / reseller home): the latest TapTap news, the three liveliest posts, "needs an answer".
* **Spaces:** 📣 TapTap news (only TapTap posts, everyone replies), 👋 General, 🛠️ MikroTik & routers, 📈 Selling &
  growth, 🤝 Market & partners, 💳 Wave & payments, 💡 Ideas for TapTap, 🎉 Wins & photos.
* **Post kinds:** post, **question** (the person who asked taps *This solved it*; the answer is shown at the top),
  **tip**, **poll** (2–6 choices, open 1–30 days, results after voting), **idea** (people vote ▲; TapTap sets *Under
  review → Planned → In progress → Done / Not now* and everyone who voted is told), **win**, and **TapTap news** for
  staff (pinned, pushed to every phone).
* **Replies** can answer a reply (quoted), **reactions** 👍 ❤️ 🎉 😂 🙏 💡 on posts and replies, up to 4 **photos** per
  post and 1 per reply (re-encoded by TapTap: JPEG, ≤1600 px, no location data), **@mentions** with suggestions,
  safe links, edit and delete your own.
* **Feeds:** For you (lively and recent first), New, Unanswered, Ideas (most voted), Following, Mine; per space; search.
  "New" marks what came since your last visit; a "N new posts" pill appears while the page is open.
* **While typing a question** TapTap shows questions already asked that look like it.
* **First visit:** a welcome card with *Introduce yourself* (pre-filled).
* **Points & levels:** your reply chosen as the answer +15, a reaction to what you wrote +2, a post +2, a reply to
  someone +1, your idea planned +10 → 🌱 Newcomer, ⭐ Regular (25), 🤝 Helper (100), 🧠 Expert (300), 🏆 Legend (800).
  Badges: TapTap team, Vetted seller (Market), Top helper (top 3 of the last 30 days), Solved N, Founding member
  (joined before February 2027; shown on the profile). **Top helpers** board for the last 30 days.
* **Notifications:** a reply to you or to your reply, a mention, your answer chosen, your idea's status, reactions
  (grouped, no push), new replies in posts you follow (grouped, no push), TapTap news. On the web: the Notifications
  page and the sidebar count; on the phone: a push (its own "Community" channel, switchable on the Notifications screen).
  Opening a post marks its notices as read. Each person chooses in their profile what reaches their phone, and can hide
  their business name.
* **Monday morning nudge:** people with the phone app who have not come by for 3 days get one push a week:
  "N new posts this week · most talked about: …" (only when there were at least 3 posts; can be switched off).

## Keeping it kind (TapTap team)

* On any post: pin (days), close for replies, hide (with a reason the author sees), move to another space, pause the
  author (days), set an idea's status. On replies: hide, pause the author.
* **Reports:** anyone can report a post or reply (spam, rude, scam, wrong advice, other). **Three reports from different
  people hide it** until the team looks (*Community › Reports*: Keep it / Hide / Pause author). TapTap's own posts are
  never hidden by reports.
* Limits: 6 posts an hour, 40 replies an hour, 40 reactions a minute, 20 reports a day per person (staff are not
  limited); the same post twice within 10 minutes is refused.

## Light

A feed page is a handful of queries (authors, reactions, polls and photos are read in bulk; counters live on the
rows). The unread count is cached per person and cleared when it changes; top helpers, stats and the Overview card are
cached for minutes. Photos are served with a 7-day private cache and an ETag.

## Phone app 1.12

More › **Community**: the feed with tabs and spaces, your level, posts with reactions, polls, votes and photos, the
post page with replies (reply to a reply, react, *This solved it*, delete, report), writing a post (kinds, space,
poll choices, a photo) and Community notifications. A community push opens the post. New Android channel
`tt_community` (made by `tool/configure_platforms.py` in the build).

## Files

* New: `core/community.py`, `core/views_community.py`, `core/views_mobile_community.py`, `core/models_community.py`,
  `core/migrations/0148_community.py`, `core/templatetags/community_tags.py`, `templates/core/community/*.html`
  (home, post, notices, member, _card, _who, _av, _side, _left, _teaser), `static/css/community.css`,
  `static/js/community.js`, `core/tests/test_community.py` (14 tests), `mobile/lib/screens/community_screen.dart`.
* Changed: `core/models.py`, `core/apps.py`, `core/context_processors.py` (the count), `core/mobile_push.py` (kind
  `community`), `core/tasks.py`, `config/settings.py` (beat), `templates/core/base.html` (sidebar + phone menu),
  `templates/core/partner/base.html`, `templates/core/dashboard.html`, `templates/core/partner/agent_home.html`,
  `templates/core/partner/reseller_home.html`, `mobile/lib/screens/shell.dart` (push), `mobile/lib/screens/more_screen.dart`,
  `mobile/tool/configure_platforms.py`, `mobile/pubspec.yaml`, `mobile/lib/app/version.dart`, `mobile/WHATS_NEW.md`.
