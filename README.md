<img src="assets/icon.svg" width="64" height="64" alt="">

# mini terminal

Created in [T3 Code](https://t3.codes).

Gmail, Google Calendar, weather, and your Discord, Instagram and LinkedIn messages in one Terminal window. You open
one at a time by typing simple commands. It is made for a Mac.

## 1. Install

You need Python 3.12 or newer. For Discord, Instagram and LinkedIn you also need Google Chrome in your Applications folder.
This is the only part that needs Terminal, the Mac app where you type commands.

1. Open Terminal: press Cmd+Space, type `Terminal` and press Return. Paste `python3 --version` and press Return. If the
   number is lower than 3.12, or your Mac offers to install developer tools instead, get Python from
   [python.org](https://www.python.org/downloads/). Then open a new Terminal window.
2. On this project's GitHub page, click **Code**, then **Download ZIP**, and open the ZIP. Put the folder where it can
   stay, such as your home folder. Then type `cd` and a space, drag the folder from Finder
   onto the Terminal window, and press Return.
3. Paste these lines one at a time. The second needs the internet:

```
python3 -m venv --clear .venv
.venv/bin/pip install -e .
.venv/bin/mt setup
```

If the second line ends with `ERROR`, check your internet connection and the Python version from step 1.
An old Python can say `File "setup.py" or "setup.cfg" not found`. Then paste the lines again.

The last line opens the setup page in your browser.

## 2. Add the two apps

On the setup page, click **Add Mini Terminal to Applications**. This adds two small apps to the Applications folder
inside your home folder, so you never have to type a command to start:

- **Mini Terminal** starts mini terminal.
- **Mini Terminal Setup** opens the setup page again.

To open one, press Cmd+Space, type its name and press Return.

- Keep this folder where it is, because the apps start the copy in it. If it moves, they tell you what to do.
- Your Mac may ask whether Terminal may open files in this folder. Choose Allow, or mini terminal can't start.
- Opening the apps by hand has not been tested yet.

## 3. Connect your accounts

Do this on the setup page too. Connect only what you want, then click Done.

- **Gmail** needs an *app password*: a separate password that Google makes for one app. Your account must
  have 2-Step Verification on. Some schools and workplaces don't allow app passwords. You can connect
  several.
- **Google Calendar** needs the calendar's *Secret address in iCal format*, from its settings page. Anyone
  who has that address can read the calendar, so don't share it. The app can't change your calendar.
- **Weather** only needs a city.
- **Discord, Instagram and LinkedIn** could limit or ban your account for this. Read [the risks](#discord-instagram-and-linkedin-are-unofficial)
  first. They open a separate Chrome window where you sign in. When you see your DMs, quit that window with Cmd+Q.
  Your normal Chrome isn't affected.

If an account says **Not finished**, its password isn't on this Mac, perhaps because saving it was cut short. Connect
it again, or disconnect it. If the page says your settings file is damaged, it can keep that file under another name and
let you start fresh.

## 4. Use it

Open **Mini Terminal**. Then type a command and press Return:

| Type | What happens |
| --- | --- |
| `today` | The weather, what is left of today's calendar, and how many important emails there are, with the newest four. Marks nothing as read, and leaves Discord, Instagram and LinkedIn alone |
| `open gmail` | Unread email that Gmail marks important, and starred email: the newest 25 from each account |
| `open calendar` | Today and tomorrow |
| `open week` | The next seven days |
| `open free` | When you're free today and tomorrow, 9 AM to 10 PM. All-day events are named, but don't count as busy |
| `open weather` | The next 24 hours |
| `open discord`, `open instagram`, `open linkedin` | Your DMs. On LinkedIn, only messages: no feed, jobs or invitations |
| `3` | Opens item 3 in a list. The arrow keys and Enter work too, but not in the first half second after going back |
| `dm sam` | Opens your chat with Sam, after you open Discord, Instagram or LinkedIn. Groups with Sam in them are skipped: type a group's whole name to open it, such as `dm book club`. If it isn't clear who you mean, you get a list to pick from. `open dm with sam` does the same |
| `more` | Instagram only: loads older chats, up to three batches at a time. The list starts with only the newest. If nobody listed matches, `dm sam` also looks through up to ten batches, and then waits for Enter before it opens the chat. Not tried on the real site yet |
| `show` | Brings up the hidden Chrome window of the site that's open. Press Cmd+H there to hide it again |
| `reply` | Replies to the email you're reading. Ctrl+S sends, Esc cancels. Shift+Tab, then the arrows, shows every address if they don't fit |
| `email sam` | Writes a new email, once Gmail is open. Use a name from the list or a whole address |
| `back`, `refresh`, `close` | Go back to the list, load again, close what's open |
| `city Seattle` | Changes the weather city |
| `help` | Shows the commands |
| `quit` | Leaves. Ctrl+Q also works, except while you're writing an email: press Esc first. Ctrl+C doesn't quit |

Use the up and down arrows or Page Up and Page Down to scroll.

**In a chat, whatever you type is sent when you press Return.** Commands there start with a slash:
`/back`, `/dm sam`, `/show`, `/refresh`, `/close`, `/quit`. `/help` lists them, and `/clear` removes the texts marked "Not sent".
Typing `quit` without the slash sends that word to your friend. `help` asks first.

Good to know:

- Opening an email marks it as read, as in Gmail. Opening a chat can show the other person that you've seen it.
- Ctrl+S does nothing until the box for the email has appeared.
- Esc closes an email you're writing and keeps it as a draft. Drafts and unsent messages are forgotten when you quit,
  so quitting asks first if there are any.
- If the app says a message is *not confirmed*, it may or may not have been sent. Check the chat before you
  send it again. The app never sends it again by itself.

## Discord, Instagram and LinkedIn are unofficial

None of them offers a way for a personal app to read your messages, and their rules restrict automating an ordinary
account. This app opens the real website in its own Chrome window, reads the page, and types into it for you. A site may
well see that as automation, so use it at your own risk, and not with an account you can't afford to lose. That means:

- **The site may ask for a security check, or limit or ban your account.** Nothing in the app prevents that. `more`, and
  `dm` with a name that isn't listed, make Instagram load more than usual. Email, calendar and weather work without these sites.
- That window is hidden, as if you had pressed Cmd+H, but Chrome's icon shows in the Dock. For a moment as it starts, Chrome may
  take your typing. To see the window, type `show`, or `/show` in a chat. Signing in uses a normal window.
- If the site asks you to sign in or pass a check, the app stops and tells you. It doesn't try to get around it.
- It can stop working whenever the site changes its page. To see what the app can still read, quit mini terminal, go to this folder in
  Terminal as in step 2 of Install, and run `.venv/bin/mt check discord`, or the same with `instagram` or `linkedin`. It asks
  first, loads the page that lists your chats once, opens no chat and sends nothing. The report has no names or messages
  in it, so you can show it to someone who is helping you.
- All three sites must be set to English.
- **Sending has never been tried on any of the real sites**, only on practice pages. Check your first message in the site
  itself. What has been tried on the real ones:
  - **Discord:** signing in and finding the chat list. Reading a chat is untested.
  - **Instagram:** signing in, and how the page is laid out, seen once for the chat list and once for one group chat. Opening
    and reading that chat works on a recording of it. How your own messages and one-to-one chats look is still a guess.
    Only the last few messages show, because the site draws no more.
  - **LinkedIn:** nothing. Run the check above before you open it.
- LinkedIn must be set to send with Enter. If it isn't, the app says so and sends nothing.

## Where your sign-ins are kept

Everything is on your Mac:

- **Gmail app passwords and secret calendar addresses:** in the Keychain, where your Mac keeps passwords, under the
  name `mini-terminal`.
- **Discord, Instagram and LinkedIn:** in the separate Chrome window's own files. This app never sees those passwords.
- **Your city, email addresses and the names you chose:** in `~/.config/mini-terminal/config.json`, without passwords.

The app talks directly to Google, Discord, Instagram and LinkedIn. For weather, it sends your city to
[Open-Meteo](https://open-meteo.com), which needs no account.

## Disconnect an account

Quit mini terminal. On the setup page, click **Disconnect** next to the account, then **Yes, disconnect**.
That removes the sign-in from this Mac only. To finish the job:

- **Gmail:** delete the app password at
  [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
- **Google Calendar:** in the calendar's settings, reset the secret address.
- **Discord, Instagram and LinkedIn:** log out that device in the site's own settings.

## Remove everything

1. On the setup page, disconnect each account. Deleting the folder alone leaves your sign-ins on this Mac.
2. Click **Remove from Applications**, then Done.
3. If you ever ran `mt install`, go to this folder in Terminal as in step 2 of Install, and paste this line. It removes
   the link, and leaves any other program called `mt` alone:

   ```
   m=$(command -v mt); [ "$m" -ef .venv/bin/mt ] && rm "$m"
   ```

4. Drag this folder to the Trash.
5. Your city, and any damaged settings file you kept, are still in a hidden folder. In Finder, choose Go, then Go to
   Folder, paste `~/.config` and press Return. Drag `mini-terminal` to the Trash.
6. If you ever started fresh after a damaged settings file, passwords from before may be left. Open the Keychain Access
   app, search for `mini-terminal`, and delete what it finds.

## If you like Terminal

`.venv/bin/mt install` makes the word `mt` work from any Terminal window. It adds one link and changes nothing else.
Without it, type `.venv/bin/mt` in this folder. Everything on the setup page can also be done with commands, such as
`mt status` and `mt disconnect`. `mt help` lists them.

## For developers

```
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q -n 3 --dist worksteal
```

The tests use only fake accounts and local pages. `tests/test_terminal.py` runs the real `mt` in a
pseudo-terminal. To try the app by hand with fake data:

```
MINI_TERMINAL_HOME=$(mktemp -d) .venv/bin/python tests/fake_mt.py
```

## License

MIT, see [LICENSE](LICENSE). The libraries it installs have their own licenses.
