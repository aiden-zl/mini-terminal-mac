# Invariants

What must always be true, and how sure we are. The tests are in `tests/test_properties.py`.

- **Proved**: every case within the stated bounds was run. Nothing is claimed outside them.
- **Tested**: a random search found no counterexample. That is evidence, not proof.
- **Broken**: a counterexample exists. Its test is marked `xfail(strict=True)`, so the suite fails as
  soon as the defect is fixed. Remove the mark then.

Nothing here has been checked on the real Discord, Instagram or Gmail.

## Proved, within bounds
| Invariant | Bounds |
|---|---|
| The sending rules below | From one open Discord chat, every order of 4 steps out of 11 (14,641): write and Enter, type into the box as it is and Enter, Enter, a quick second Enter, `/back`, open chat 1, open chat 2, the site finishes a job, the site's job fails, a result arrives, the poll timer fires. 5 steps (161,051) with `PROPERTY_SEARCH` set. |
| The same rules, and those for lists | From a chat list that has just appeared, every order of 4 steps out of 13 (28,561): Enter, a quick Enter, write and Enter, `2`, `back`, Esc, `open dm with bob`, `/back`, `refresh`, the site finishes a job, fails, or wants a login, a result arrives. |
| In Gmail, a quick Enter opens nothing, only the email on the chosen row opens, and a late result never changes a page that isn't waiting for it, closes Gmail behind an open email box, or goes unmentioned if an account failed | From a list with one of two accounts still to come, every order of 4 steps out of 11 (14,641): `2`, `back`, Esc, `refresh`, `email sam`, `help`, `city Paris`, typing `1`, Enter, a quick Enter, a result arrives. Whatever is left then arrives too. |
| `clean()` never lets through a control character, line separator, half character or bidirectional override | Each of the 1,114,112 Unicode code points alone, and all of them in one string |
| All-day events show on the right days | One event, today = 2026-12-31, starting 4 days before to 3 days after, with no end or lasting 1 to 5 days |
| Discord and Instagram: nothing touches the page after a stop; at most one Enter per send, only after a look at the page since typing; "not sent" exactly when Enter wasn't pressed; `chats()`, `leave()` and `close()` end with no chat showing; a sign-in page that was seen is called that, and nothing is done to it | Every order of 1-2 of 7 calls (3 with `PROPERTY_SEARCH`), from closed or one open chat, none or one of 10 faults at every use of a stand-in page (68,434 cases) |
| A reply goes only to addresses the header names, or is refused | 11,110 From headers of 1-4 of 10 words; 512 From/Reply-To/To combinations |
| Every part of an email is shown or named | 1,767 emails, 9 kinds of part, 3 kinds of box |
| Only a nameless picture with a Content-ID, not marked as an attachment, goes unmentioned | 12 kinds of picture in 3 kinds of box |
| Connecting is undone completely; disconnecting never leaves a secret behind | One window, one failure at any step, Gmail only. With two failures while connecting, whatever is left is listed and can be disconnected |
| Two windows end as if one had run after the other, with settings and Keychain agreeing. With one failure, no secret is left unlisted | 134 orders without a failure, 2,999 with one, Gmail only. The windows are stand-ins; the lock between them is real |
| Free and busy minutes never overlap and cover the hours | 18,160 cases of up to three events, 4-minute hours |
| Free lengths add up, and the week lists an event on exactly the days it touches | One event, half-hour and quarter-day steps, including clock changes |
| `mt check`'s report doesn't depend on the page's text | 5 fillings, 10 faults at every use of a stand-in page |

These run the app's real `MiniTerminal` and `Worker` code, with stand-ins for Textual's widgets and event loop,
the thread and the site. A job is one indivisible step, so a crash halfway through a job isn't covered.

## Tested
**Sending** (400 random runs of up to 50 steps, on both sites, with failures, sign-in requests and late results)
- A message is sent at most once for each time Enter is pressed on it. An Enter answered with "Not sent" allows none.
- It goes only to the chat named on screen when it was typed, and only while the site has that chat open.
- Text starting with `/` is never sent. Other text is sent whole, apart from spaces around it.
- Text typed in one place never turns up in another chat's input.
- A message that may already have been sent goes again only after a warning, and an Enter at least half a second later.
- That warning ends only when the same words, from the user, appear below the last known message. They then leave the
  input too, so the next Enter can't send a second copy (example tests in `tests/test_screen2.py`, not a search).
  The same words sent from a phone in that moment would also end it.
- The word `help` alone is sent only by a second Enter, at least half a second after the question (example tests).
- Quitting asks first if a draft or a failed message would be lost, and the answer counts only while the question is
  still on the screen.
- A new message typed after one that failed or was refused is never joined to it.
- Nothing typed in a chat is run as a command, whatever fails while it is typed. The chat's page stays.
- An empty Enter opens only the highlighted row, never within half a second of the list being drawn, or of a command, Esc, or
  another Enter that came too soon, so a key held down opens nothing. After going back from a chat, that chat is
  highlighted, and an Enter half a second later opens it. The arrow keys and a failed opening lift the wait. What counts is
  when the key was pressed, not when a busy app gets to it (example tests from 14 places, in `tests/test_screen3.py`).
- Ctrl+S sends no email, and Enter no message, if pressed before the email box or chat was drawn (example tests).
- Letters, Enter, Tab, Shift+Tab and Backspace reach an email box in the order typed, and letters, Backspace, Delete, the
  arrows and Enter a chat, also if typed before the box opened (280 random orders of up to 12 keys, in `tests/test_screen3.py`).
- A late result never moves the user to another screen, and never shows one chat's messages in another.
- Only one poll timer runs, and only in an open chat. A chat the user has left is never opened or read.
- `discord_dm` itself also refuses text starting with `/`, and several lines.

**Display**
- Hostile names, messages, previews and errors never put a control character in the chat screens.
- Before wrapping, only a real sender's name or the app's own note starts a line of a chat.
- Someone else's name that could pass for the user or for the app's note is shown in quotes, such as `"You"`.
  A name with nothing visible in it is shown as `(no name)` or `(unknown)`.
- Any email, however malformed, gives a safe body and sender, and a date that can be shown.
- A web page is written out to about 1 MB at most before it is cut, or twice that if it ends in one long block of code.
  A page that is cut always says so (example tests).

- In a web page email, two blocks, cells or list items never join into one word or number, and a raised number is marked (`$19^99`).
  Every word a browser shows is shown, also after stray or missing tags, and so is a picture's description. An email of only
  undescribed pictures says so (`tests/test_mail_words.py`, like the next two).
- Text and subjects are read in the wider of two character sets that share a name. A byte that isn't UTF-8 is read as Western
  European, but never in an address.
- No repeated pair of 14 characters in a reply's header, no kind of blank space and no character set takes time squared. A From or
  Reply-To of over 10,000 characters isn't read: the sender shows as unknown and a reply is refused.

**Discord and Instagram**
- A Discord chat is never listed under part of its name. `unread, Sam Lee` is only read as an unread Sam Lee when
  the row draws `Sam Lee` and not the longer text. If the row draws neither, the whole label is listed as the name.
- In a one-to-one Discord chat, the two people are never mixed up. If their names are equal, it refuses.
- An Instagram sender is the name above the message, or else the username. If the name can be read in two ways, all of it is shown and it
  never counts as the user's. A chat named `You` is refused.
- "Sent" is said of a Discord message only once as many equal ones have arrived as may still have been on their way, whatever
  the computer's clock says. Without an equal one in doubt, a message that arrives in time is confirmed.
- Discord's box is emptied only of the app's own text, in the chat it was typed in. Other words, another chat's draft and
  what is written after Discord took the message stay (example tests in `tests/test_review8.py`, with the change at 3 moments).
  If the app's text may be left in there, the first 200 characters of the error say so, also if the page stops answering at
  any moment. On Instagram that last part holds only up to Enter.
- `_same`: every typed character is shown, in order, and nothing else. It allows only for spacing, Markdown, a `/`
  after a bare site address, and how an emoji is written. `ORDINARY` lists the messages checked to confirm.

**Finding a chat**: `find` agrees with a simple model on ASCII names, and always finds a chat by its whole name.
An accent or vowel sign counts as part of its letter, both ways of storing an accent match, and a name with nothing
visible in it finds nothing. A chat without a name is found only by the whole of what is shown instead, `(no name)`. No chat
opens by itself for part of its name unless that part has a letter or digit in it (`tests/test_review9.py`, like the next).

**Weather**: a place is picked only if it fits every part typed after a comma, and every place offered is accepted as offered.
An answer from the service that is damaged, or has a strange value in any one place, is explained in plain words.
Settings that can't be opened are never taken for empty ones.

**Email replies**
- A reply goes to exactly Reply-To, else From. A reply to my own mail goes to the others it went to.
- An address inside the sender's name never becomes the recipient (names without `,` `;` `:` `<` `>`).
- A reply still being sent can't be sent again, and its result names its address (example tests in
  `tests/test_reply_sending.py`, not a search).
- In-Reply-To and References keep the whole thread, up to 40 earlier messages.

**Calendar**: timed events, single or repeating daily to weekly, land on the same days and start times as a model
that walks through the event in 15-minute steps. Nine time zones, including the days their clocks change.
Wall times skipped by a clock change are left out.
Free time today and tomorrow matches a model that asks about each minute in turn, for up to six events in two
calendars, around clock changes. The seven-day view matches reading every event. Both are tested, not proved.
Skipping events that miss the days shown gives the same events and count as reading them all (600 random calendars each run).
An event is counted as unreadable, never shown at a guessed time, if its time is in a zone nobody describes, if it
cancels repeats with `EXRULE`, or if it repeats too often to work out (`tests/test_unclear_calendar.py`). This counts
even if the event ended years ago, so such a calendar always says "Maybe free".
A day is called empty only if every calendar was read, and events are listed in the order they happen, also in the hour that
comes twice.

## Broken
No counterexample is known right now. One expected failure is left, a limit and not a bug: a boundary only Python sees inside
a file that is skipped (`tests/test_mail_slow.py`).

## Fixed since they were found
Letters typed after Enter no longer join the message, and wrapped lines keep their indent.
A paste of several lines is refused whole. `_same` no longer lets letters go missing around a symbol. Discord
groups always show real names, so nobody there can pass for the user. `_same` no longer treats `at 10:30:45` and
`at 1045`, or two different emoji, as equal. An Instagram friend named `You replied to Sam` is no longer the user.
A Discord name can no longer pose as another chat. A sender's name can't pose as the user or the app, an invisible
name opens no chat, chat search understands accents, every line of an unconfirmed text is indented, and the status
line drops escape codes. A chat that fails to open stays on its own page, so Enter can't open another. An event
given as a start and a `DURATION` no longer ends an hour off across a clock change. A single event given in UTC in
the hour that comes twice keeps its times, and so does a changed repeat. A repeating event moved for "this and all
following" days, with times in UTC in a file with its own zone, moves for all of them. Enter now goes only to the message box that was checked, and nothing is
typed after a security check. Two windows saving at once, Ctrl+C or a kill partway no longer leave a secret that no
setting mentions (also checked with programs that are really killed, in `tests/test_settings_lock.py`). A list that
fails never leaves a chat showing, and a sign-in page that was seen is always called that, with nothing loaded over it.
A reply goes only to addresses the header clearly names; if it names someone else beside the user, or Python's reading
of it differs from what is written, the reply is refused, and nobody is suggested for a new email from it. Invitations,
CSV files, nameless files, documents beside the text, and text in broken or very deep boxes are named under an email.
A sender's name of quote marks no longer freezes the list, and raised cents no longer join a price. A 216 KB page no
longer takes 200 MB of memory. A misspelled state before the country is no longer ignored, and a weather answer that
isn't JSON is explained in plain words.
On Discord, a third equal message is no longer called sent when the second arrives, a late message no longer keeps its words
in doubt until the app closes, words typed in Chrome are neither deleted nor make a delivered message unconfirmed, and
a friend whose status is `(group message)` keeps their name. Looking for a chat stops after 1,000, like listing them.
A group member named `You` on Instagram is no longer the user, and text left in the box is mentioned on both sites, also if
the page stops answering. Their tests now run as normal tests.

## Not covered
- A number raised or set apart only by a page's style sheet, or by its size alone. It still joins the one before it.
- Pictures without a description, in an email that also has text and loads them from the web. They go unmentioned.
- An email's third version of its text, for Gmail's own page (AMP), if it says something the shown version doesn't. It goes
  unmentioned, like the web page version of an email that is shown as plain text.
- A key held down whose first repeat comes more than half a second after the press, as with the longest delay in the Mac's
  keyboard settings. That repeat looks like a new press.
- A message the user sends by hand in Chrome or on a phone, with the same words as one the app couldn't confirm. The page
  doesn't say which is which, so it can stand in for the app's own. On Discord, so can one from a group member with the
  user's name. This lasts until the doubt is settled:
  every message with those words since the first unconfirmed one must show, neither more nor fewer than Enter was pressed.
- Two faults in one Discord or Instagram run, calendars in the settings proofs, and link addresses in emails, which are
  never shown.
- Which emoji a name or smiley stands for. `_same` takes `:smile:` or `:)` for any one emoji, and an emoji for any
  emoji name, as the page doesn't say. A wrong confirmation still needs another new message of the user's own,
  otherwise the same, such as one sent from a phone in the same seconds.
- How the real Discord draws a chat's row and an emoji. If the row draws no name, unread chats are listed as
  `unread, NAME`, and sending there is refused.
- Invitations the user declined, which may count as busy. The file doesn't say which guest the user is.
- A time without a zone, in a calendar whose own zone (`X-WR-TIMEZONE`) nobody describes. It shows as local time.
- An event from 2:30 to 3:30 AM on the night clocks go forward. It shows as 3:30 to 3:30, with no length.
- A repeating event given in UTC, in a file with its own zone, keeps its clock time there when the clocks change.
- Names that only look alike, such as Cyrillic letters or two people with the same name.
- A Discord message whose Enter did nothing keeps its words in doubt until the app closes: later equal ones arrive but are
  called unconfirmed. The app can't prove that Discord never took it.
- If the user turns to another chat while Discord's box is being emptied, the text in that chat's box may be left selected.
- Whether the real Discord empties its box for the two keys the app presses, and lets the page's own check stop them.
- The browser steps of `send` and `open_chat`, which only the fixture page tests check.
- Whether Discord or Instagram treat other text as a command, such as an invisible character before `/`.
- Two copies of the app running at once, and the gap between a site accepting a message and a crash.
- Settings and Keychain after a power failure, and secrets left unlisted by a crash before 2026-12-27: macOS isn't asked
  what else it holds.

## Can the tests fail?
On 2026-12-27, 25 deliberate breaks were made one at a time in a throwaway copy, never in the repository.
23 were caught:

| File | Break | Caught by |
|---|---|---|
| app.py | Typed text stays in the input when leaving a chat | `TestSending` |
| app.py | A queued send goes to whichever chat is open later | `TestSending`, `test_every_short_sequence_from_an_open_chat`, `test_a_failure_heard_in_another_chat_returns_only_to_its_own` |
| app.py | A failed send is retried | `TestSending`, `test_every_short_sequence_from_an_open_chat`, `test_a_failure_heard_in_another_chat_returns_only_to_its_own` |
| app.py | Unknown `/` text is sent | `TestSending`, `test_what_is_typed_is_sent_whole_or_not_at_all` |
| app.py | Late results are used | `TestSending`, `test_every_short_sequence_from_an_open_chat` |
| app.py | The poll timer is never stopped | `TestSending`, `test_every_short_sequence_from_an_open_chat`, `test_a_failure_heard_in_another_chat_returns_only_to_its_own` |
| app.py | Sending is allowed before the chat has opened | `TestSending` |
| app.py | A refused Enter is also queued to send | `TestSending` |
| app.py | Abandoned jobs still reach the site | `TestSending`, `test_every_short_sequence_from_an_open_chat` |
| app.py | A failed text is kept under the chat now open | `test_a_failure_heard_in_another_chat_returns_only_to_its_own` |
| text.py | `clean` lets one control character through | `test_clean_on_every_character`, `test_clean_on_whole_strings`, `test_only_real_senders_start_a_line` |
| chat.py | Message lines aren't indented | `test_only_real_senders_start_a_line` |
| chat.py | `find` matches inside words | `test_find_matches_only_the_start_of_words` |
| mail.py | Reply-To is ignored | `test_reply_goes_to_exactly_the_right_people` |
| mail.py | An address in the sender's name is trusted | `test_a_senders_name_never_becomes_the_recipient` |
| mail.py | Earlier References are dropped | `test_reply_keeps_the_whole_thread` |
| mail.py | Headers limited to 78 columns | nothing |
| cal.py | An event at midnight also shows the day before | `test_timed_events_match_a_simple_model` |
| cal.py | No extra days are searched | `test_timed_events_match_a_simple_model` |
| cal.py | All-day events last a day too long | `test_every_short_all_day_event` |
| discord_dm.py | `_same` lets letters go missing from any text | `test_same_accepts_markdown_and_rejects_other_words` |
| discord_dm.py | Shortest name match in `DM_LABEL` | nothing |
| discord_dm.py | Equal names are allowed in a one-to-one chat | `test_discord_direct_chat_never_mixes_up_the_two_people` |
| discord_dm.py | Discord accepts text starting with `/` | `test_discord_refuses_commands_and_several_lines` |
| instagram.py | Names starting with You count as the user | `test_instagram_sender_is_the_heading_name` |

The two that weren't caught seem to change nothing. Both `DM_LABEL` patterns gave the same answer on all 597,870
labels made of up to 6 pieces from a list of 9, and Python 3.14.6 no longer breaks Message-IDs at 78 columns.
`TestSending` is the random search for the sending rules.

Nine more breaks were made the same way after `_same`, the Discord chat list and the Instagram sender were rewritten.
Six were caught at once. Cases were added for the other three, all in `_same` (digits between colons, a lone symbol,
and `_` inside a word), and all nine are now caught.

On 2026-12-30, 17 breaks were made the same way in the fixes to weather.py, cal.py, config.py, cli.py and chat.py that
`tests/test_review9.py` covers. All were caught.

On 2026-12-30, 16 breaks were made in the new Discord sending, clearing and list code and the shared code in `browser.py`.
14 were caught at once. A test was added for one (the note about text left in the box being cut off) and an example for the
other (a doubt settled by a late failure). All 16 are now caught.

## Running
`pytest tests/test_properties.py` uses the same examples each time. `PROPERTY_SEARCH=20 pytest -n 6
tests/test_properties.py` tries 20 times as many new ones and takes a few minutes. Turn every new
counterexample into a fixed example.
