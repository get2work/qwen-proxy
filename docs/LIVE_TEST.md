# Live test with two real accounts

[Several accounts](ACCOUNTS.md) were tried once with two real logins, on a Mac on 24 December 2026. Both answered, also at the same time, and nothing was shared. A conversation moved from one account to the other with its file, picture, project instruction and history (reason `return`), and a closed Chrome was opened and still signed in. **Not seen for real yet: a move at a limit, a move at a captcha, and Qwen Code with two logins.** These checks help you try it yourself. They tell you what to do, ask before every step that sends something to Qwen, and write a short result that you can send to us.

> **Using several Qwen accounts to get past limits may break Qwen's terms. Qwen could restrict or close any of them, your main one included.** Use a second account that you can afford to lose.

**Account 1** is the login that qwen-proxy has always used. **Account 2** is the one you add.

## From the dashboard

1. In **Accounts**, add a browser account and sign in there. Put both accounts in a group, default first, that also takes requests without a project. For `code`, add and sign in to the second Qwen Code account too; the check uses the first group with two Code logins.
2. Open **Overview → Checks → Live check** on the proxy computer or a trusted WireGuard device. Choose `look` first. Choose account 2 if there is more than one added browser account. Review the check and start it. **Opening the page never starts anything.** The table below gives the order and costs. You can run `accounts`, `side-by-side` and `followup` separately too.
3. Follow the private directions. For `chrome` use another browser for the dashboard, since the check asks you to quit your everyday Chrome. For `alerts` you can send the test alert from here. Before `move`, `code` or `summary`, close other clients: any settings you change affect them too. Open **Settings** in a separate tab. Make the changes yourself and come back to confirm. You are asked separately before spending quota. If you cannot verify what happened, choose **I cannot say**.
4. For `restart`, **copy the first report before quitting**. Only when it says the first part is done, quit Qwen Proxy, quit account 2's Chrome, and open Qwen Proxy again. Go back to Live check and start **`after-restart`** within an hour with the same accounts. It asks again before sending. Nothing continues by itself, and an ordinary restart interrupts any other check.
5. **Copy report** takes only the shareable text. Do not share the private directions. The server keeps one current check across tabs and trusted devices. Leaving the page does not stop it: open Live check again to answer or stop it. Each question waits 15 minutes and the run has an hour. Stopping cannot take back messages already on their way. Run `undo` even after a stop to review changes and test chats. Restore settings and delete only the test chats you verified yourself.

The dashboard uses the same `qwen-livecheck` folder, undo record and lock as the command. It saves `send-this-....txt`, **not** the private transcript. It never uploads reports. The instructions below include the optional terminal commands and explain what to look for at each step.

## The steps and what they cost

| Step | Check | Messages, normally | At most | What we learn |
|---|---|---|---|---|
| 1 | `look` | 0 | 0 | Is everything set up |
| 2 | `chrome` | 0 | 0 | Two Chromes side by side, and the right one comes to the front |
| 3 | `all` | 6 short | 56 | Both accounts answer, also at the same time, and share nothing |
| 4 | `restart` | 3 short | 24 | A conversation goes on after a restart. A closed Chrome opens and is still signed in |
| 5 | `move` | 2 short, 4 small uploads | 16 | A conversation goes to the other account with file, picture and project instruction |
| | *Only if you want to:* | | | |
| 6 | `alerts` | 0 | 0 | You hear the sound, and your phone opens the page of the right account |
| 7 | `code` | 2 or 3 short, on Qwen Code | 16 | Qwen Code moves between two logins |
| 8 | `summary` | 2 or 3 **long** | 8 | Is a summary by the real model any good. About 36 thousand tokens |
| 9 | `happened` | 0 | 0 | What a real limit or captcha did, after you met one |
| | *At the end:* | | | |
| 10 | `undo` | 0 | 0 | Your settings are as before, and which test chats to delete |

- **Steps 1 to 5 are the important ones:** 11 short messages. Do them in this order.
- **"At most"** is for a very bad day: when Qwen is busy or answers badly, qwen-proxy may ask again by itself, up to 8 times per message. The result says how many went out.
- **Nothing here tries to reach a limit or to cause a captcha.** Please do not try either.

## Part 1: Get ready

If the app runs your server, try [updating from Overview](desktop.md#subsequent-updates) first. If you already have **Live check**, use [the dashboard steps](#from-the-dashboard) instead of the commands below.

The commands are the same on a Mac (in Terminal) and on Windows (in PowerShell). Type `qwen-proxy` the way you always start it.

1. **Quit qwen-proxy:** press Ctrl+C in its window, or choose **Quit Qwen Proxy** in the menu bar or notification area app.
2. **Update it.** The checks come with the update. Type:

   ```sh
   qwen-proxy update
   ```

   This installs nothing yet. It prints a long line that ends with `qwen-proxy.git"`. Copy that whole line, paste it into the same window and press Enter. Wait until it is done. (If `to update` stands in front of `python -m pip` in it, see below.)

   In the app you can choose **Check for Updates** and then **Install Update...** instead. Then it starts again by itself.
3. **Start qwen-proxy again** as usual, and look at the address it shows, normally `http://127.0.0.1:8090`. If it is another one, add `--url http://127.0.0.1:NUMBER` to every check.
4. **Open a second window** for the checks.

### If it prints `to update` and `python -m pip`

Then your qwen-proxy is still an old version. Its line looks like this:

```
to update  python -m pip install --force-reinstall --no-deps "qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"
```

The words `to update` are not part of the command, and the command only works with the right Python. You need this once:

- **On a Mac:**
  1. Type `command -v qwen-proxy`. It shows where qwen-proxy is: a path that ends with `/qwen-proxy`. If there is an `=` in it, the path is what comes after that.
  2. Type `head -1`, a space and that path. It shows `#!` and another path. That is the right Python.
  3. Type that second path without the `#!`, then a space. Behind it, paste the end of the line that `qwen-proxy update` printed, from `-m pip` on. So `to update  python` is left out. Then press Enter.
- **On Windows,** activate the environment that you installed qwen-proxy in, for example with `& $HOME\qwen-proxy-venv\Scripts\Activate.ps1`. Then run the line from `python` on, without `to update`.

## Part 2: Add the second account

1. Keep your own everyday Chrome open. Then:

   ```sh
   qwen-proxy accounts add browser spare
   ```

2. A new Chrome window opens. Sign in to chat.qwen.ai there **with the second account**. Take care that it is the right one: the first login that qwen-proxy sees there stays that account's. The Terminal waits and tells you when Qwen has confirmed it. Leave that Chrome window open.
3. Put both accounts into one group, account 1 first:

   ```sh
   qwen-proxy accounts group add main
   qwen-proxy accounts group use main default spare
   qwen-proxy accounts group rest main
   ```

If you already have a group with both, keep it. If you added more than one account, add `--second NAME` to every check.

## Part 3: The five important checks

After each one, copy everything between `copy from here` and `to here` and send it to us, with one sentence about what you saw yourself. The signs mean: `+` good, `-` bad, `?` not proven, `i` information. You can stop at any time with Ctrl+C.

**Several checks ask you to look into a Chrome.** They show you the address of a test chat and ask whether you see it there. Please really look: qwen-proxy can only say which account it *meant* to use. Whose login the message really reached, only you can see. If you cannot say it, press Enter; the check then says `NOT PROVEN`.

### Step 1: Is everything ready

```sh
qwen-proxy live-check look
```

**You should see** that one group holds both accounts. `signed in: not known` for account 2 is fine.

### Step 2: The Chrome windows

```sh
qwen-proxy live-check chrome
```

It tells you what to click. For each thing you can type `s` to skip it.

- **You should see** the window of account 2 come to the front, not your own Chrome.
- **All three Chromes have the same icon.** Your own is the one with your tabs and bookmarks. Those of qwen-proxy show only chat.qwen.ai.
- **When it asks you to quit your own Chrome,** press Cmd+Q on a Mac. Closing the window is not enough there. If it still runs, the check says so and you can try again.
- **macOS may ask** whether the Terminal may control "System Events". Allow it, start the check again, and tell us that it asked. qwen-proxy itself may ask once more later.

### Step 3: Both accounts answer

```sh
qwen-proxy live-check all
```

It does `look`, `accounts`, `side-by-side` and `followup`. **You should see** `PASSED` four times. If a captcha appears, solve it in the window that shows it, and tell us about it.

### Step 4: A restart

```sh
qwen-proxy live-check restart
```

In the middle it asks you to quit qwen-proxy, close account 2's Chrome and start qwen-proxy again. **You should see** account 2's Chrome open by itself, already signed in. That the conversation goes on in a new chat after a restart is normal.

### Step 5: A real move

**Close your coding tools and other programs that use qwen-proxy first.** For a few minutes this check has you change which account comes first, and that counts for everything that uses qwen-proxy: other conversations could go to account 2 as well. Open them again when the check says that the settings are back.

```sh
qwen-proxy live-check move
```

qwen-proxy has no pretend limit. This check starts a conversation on account 2 and then lets it go back to account 1. That is a real move, only for another reason than a limit.

- It asks you to make a small project in chat.qwen.ai and to change a few settings on the dashboard. It says which ones, looks whether they are right, and has you put them back at the end. **Reset to default** is a small link under the setting.
- **You should see** that both accounts had the file, the picture and the project's instruction.
- **If it says that it needs a model that account 1 used more often:** work with account 1 as usual for a while, then try again.

## Part 4: More checks, only if you want to

### Step 6: Sound and phone

```sh
qwen-proxy live-check alerts
```

Without phone alerts it only tests the sound. **You should see** `CAPTCHA test` on the phone. That test alert opens no page of an account, so the check shows you the address that a real one would open.

### Step 7: Qwen Code with two logins

Only if you use Qwen Code. These messages count towards the weekly Agent limit, not the chat limit. Close other programs that use qwen-proxy, as in step 5. Add the second login once:

```sh
qwen-proxy accounts add code spare-code --link spare
qwen-proxy accounts login spare-code
qwen-proxy accounts group use main default spare spare-code
```

**The approval page must open in account 2's Chrome and show the second login.** If not, do not approve it, and tell us. If nothing opens, copy the printed link into account 2's Chrome. Then:

```sh
qwen-proxy live-check code
```

**You should see** both logins answer. The move itself can only be tried when login 1 has less of its week left than login 2.

### Step 8: A summary by the real model

Close other programs that use qwen-proxy, as in step 5.

```sh
qwen-proxy live-check summary
```

A very long conversation does not fit into a new chat, so the new account first writes a summary. This check sends a made-up conversation of about 100,000 characters to account 2 and counts how many of its ten decisions survive.

- **It uses a noticeable part of a usage period of account 2.** Do it on a day on which you do not need that account.
- **You should see** at least 9 of 10, and the chat with the summary in account 2.

### Step 9: When it happens, look here

Just work as usual: with both accounts in one group, a turn that meets a limit goes to the other account by itself. At a captcha it does so only if you want it:

```sh
qwen-proxy config set QWEN_PROXY_ROTATE_CAPTCHA wait
```

Restart qwen-proxy after that. If `qwen-proxy live-check look` says that `QWEN_PROXY_ROTATE` is set to off and you did not do that, type `qwen-proxy config unset QWEN_PROXY_ROTATE` too: the first version of these checks left it so. When one of the things below happened, run this **before you restart qwen-proxy again**, because it then forgets most of it:

```sh
qwen-proxy live-check happened
```

| What happens | What you should see |
|---|---|
| **A chat limit** | The answer comes from the other account, and it still knows the conversation |
| **The upload limit** | Text files still work: their text goes into the message. A message with a new picture, PDF or Office file goes to the other account |
| **Qwen Code's weekly limit** | The other Qwen Code login answers |
| **A captcha** | A sound, the right Chrome in front, and the alert on your phone opens the page of that account. With the setting above the other account answers after 3 minutes |
| **A long conversation at a limit** | It goes on with a summary |

The result says which kind of limit Qwen reported and when it should be over. **Please also tell us whether it really was over then.**

## Part 5: Undo everything

Leave out what you did not do.

1. Start qwen-proxy, then:

   ```sh
   qwen-proxy live-check undo
   ```

   The check `undo` says which settings are still different (one that you had never set goes back to its default), and lists only the addresses returned in successful test replies. **Inspect each conversation before deleting it by hand.** Older records, unanswered messages and separate summary chats are not listed: the checks cannot reliably identify them. A title alone is never proof. Your own conversations can also have a chat called `Handoff summary`. If you did `move`, review the project `live-check` in both accounts too.
2. Remove the group. Without it nothing moves:

   ```sh
   qwen-proxy accounts group remove main
   qwen-proxy config unset QWEN_PROXY_ROTATE_CAPTCHA
   qwen-proxy config unset QWEN_PROXY_ROTATE
   ```

   The last line is for those who set it with an earlier version of this guide. To keep the group but stop the moving, use `qwen-proxy config set QWEN_PROXY_ROTATE 0` instead.

3. Quit account 2's Chrome. On a Mac, click on its window and press Cmd+Q: the red button does not quit it. Then remove the account:

   ```sh
   qwen-proxy accounts remove spare --delete-profile --forget-chats
   qwen-proxy accounts remove spare-code --delete-credentials
   ```

   The Qwen account itself stays. You can close it on Qwen's site.
4. Restart qwen-proxy. Once you have sent us the results, delete the folder `qwen-livecheck` in your home folder.

## Part 6: What you send, and what you keep

On the dashboard, use **Copy report** before the next check or restart. The dashboard saves the report in `qwen-livecheck` in your home folder on the proxy computer. Only a terminal run writes both files below.

| File | What is in it |
|---|---|
| `send-this-....txt` | **For us.** The same text as **Report to share** or between the two lines in the terminal: fixed sentences, numbers, times, the name of the model, error codes, "account 1" and "account 2". Names, emails, addresses, folders, message texts and Qwen's own words cannot get in. What we do not know beforehand is written as "something else (it is in your own file)" |
| `only-for-you-....txt` | **Do not send it.** The same lines with the details: the test words, error texts, and lines of qwen-proxy's log. They can name your accounts and projects |

The other files there are for the checks themselves. Do not send those either.

**What the checks talk to:** qwen-proxy on your computer. `chrome` also talks to the Chromes of the two accounts, and opens example.com to see where a link goes. `restart` only looks whether account 2's Chrome is open. No setting is changed without your click.

## If something goes wrong

| It says | Do this |
|---|---|
| `invalid choice: 'live-check'` | qwen-proxy is still the old version. Do the update in part 1 |
| `command not found: qwen-proxy`, or that it `is not recognized` | Activate the environment that you installed it in, in every new window: `source ~/qwen-proxy-venv/bin/activate` on a Mac, `& $HOME\qwen-proxy-venv\Scripts\Activate.ps1` on Windows. If you chose another folder, use that one |
| `No module named pip` during the update | Run the same Python with `-m ensurepip`, then the update line again |
| `are not the same version` | Quit qwen-proxy and start it again. If it stays, two versions are installed: tell us |
| `nothing answers at the proxy's address` | Start qwen-proxy. If it shows another address, use `--url` |
| `Another live check runs already` | Finish it, choose **Stop check** on the dashboard or press Ctrl+C in its terminal |
| `has no Accounts page` | Update qwen-proxy (part 1) and restart it |
| `needs a second account`, `no group holds both` | Part 2 |
| `is not signed in` | `qwen-proxy accounts login spare`, or `qwen-proxy warmup` for account 1 |
| `gave no usable answer to the question who is signed in` | Your sign-in is not to blame. Try again in a few minutes. If it stays, update qwen-proxy (part 1) and tell us |
| `is already at Qwen's chat limit` | Wait until the time it gives. Nothing was sent |
| `has a captcha or a block open now` | Solve it in that account's Chrome, or wait. Do not keep trying |
| `sends turns to Qwen Code first` | Do what it says, and change it back afterwards |
| `another login may have got the message` | Look once more whether you were in the right Chrome. If you were, stop testing and tell us |
