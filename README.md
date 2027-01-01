# PaySplit

Split Apple Pay purchases in Splitwise straight from a notification — no server.

There are two versions:

| | [Free](#free-version) | [Pro](#pro-version) |
|---|---|---|
| Splitwise plan | Any | **Splitwise Pro**, for as long as you use it |
| After you pay | Copies the amount and opens Splitwise; you add the expense | Creates the expense for you |
| Setup | Import, add the automation | API key, IDs, import, add the automation |
| Stores an API key | No | Yes, in plain text in the shortcut |

Splitwise only gives API access to Pro accounts, and it stops if Pro lapses.

> Neither version has been tested on an iPhone yet. The import and the Wallet trigger still need
> checking on a device.

---

# Free version

```
Tap Apple Pay ─► payment completes ─► ~10s later: "Split Chipotle – $23.40?"
   ─► Split in Splitwise ─► amount copied, Splitwise opens ─► paste, pick who, save
```

1. Get [`dist/Split Payment Free.shortcut`](<dist/Split Payment Free.shortcut>) onto your iPhone
   (AirDrop, or iCloud Drive and Files) and tap **Add Shortcut**. It asks for nothing.
2. **Try it without paying:** run it by hand and type a merchant and an amount. It should open
   Splitwise with the amount ready to paste. Nothing is logged until you save it there.
3. [Create the automation](#4-create-the-automation), choosing *Split Payment Free*.

It needs the Splitwise app installed. The amount replaces whatever was on your clipboard, and a
notification shows the merchant so you can type it as the description.

---

# Pro version

```
Tap Apple Pay ─► payment completes ─► ~10s later: "Split Chipotle – $23.40?"
   ─► pick group / friend ─► description + amount prefilled, edit if needed
   ─► friends: choose split ─► expense created in Splitwise ─► ✅ confirmation banner
```

Built with an iOS **Wallet automation** (iOS 17+) + the **Splitwise API**.
Ignore the notification and nothing is logged.

---

## 1. Get a Splitwise API key (needs Pro)

1. Log in at <https://www.splitwise.com> with a Splitwise Pro account.
2. Open <https://secure.splitwise.com/apps> → **Register your application**.
   - Name: `PaySplit` · Description: anything · Homepage URL: any URL · Callback URL: blank.
3. Accept the terms → **Register and get API key**.
4. On the app page, under **API keys**, click **Generate API key** and copy it.

> The key has full access to your account. Never commit it or share it.

## 2. Get your IDs

```bash
./scripts/get-ids.sh
```

Prompts for the key (hidden), then prints your groups and friends, a **Targets** line
(one line of JSON) and **YOUR_ID**. You paste both in the next step. Every name in Targets
is unique: friends who share a first name get their last name, then `(#id)` if they still clash.

Requires `curl` and `jq`. macOS 15 and later ship both; on older versions, `brew install jq`.

## 3. Import the shortcut

Get [`dist/Split Payment.shortcut`](<dist/Split Payment.shortcut>) onto your iPhone:

- AirDrop it, or save it to iCloud Drive and open it in Files, **or**
- open it on a Mac that has iCloud sync turned on for Shortcuts.

Importing asks three questions:

| Question | Answer |
|----------|--------|
| API key | from step 1 |
| YOUR_ID | from step 2 |
| Targets | the one line of JSON from step 2; trim it to the groups/friends you use |

Keep the name **Split Payment**. The file in `dist/` contains no key; the installed shortcut does
(see [Caveats](#caveats)).

**Try it without paying:** run the shortcut by hand. With no Wallet input it asks for a merchant
and an amount, then carries on as normal. This creates a real expense, so delete it after.

If the import fails, [build it by hand](#build-it-by-hand).

## 4. Create the automation

Shortcuts → **Automation** → **+** → **Wallet** (**Transaction** on some iOS versions) →
select your cards → **Run Immediately** → add **Run Shortcut** → *Split Payment*
(or *Split Payment Free*), input = **Shortcut Input**.

Because it runs in the background, the prompt arrives as a notification —
tap it to answer.

## Build it by hand

Only needed if the import doesn't work. In the Shortcuts app, create a new shortcut named
**Split Payment**:

| # | Action | Details |
|---|--------|---------|
| 1 | **Wait** | 10 seconds — lets the Wallet "Done" screen clear |
| 2 | **Set Variable** `Merchant` | Shortcut Input → *Merchant* |
| 3 | **Get Numbers from Input** → **Set Variable** `Amount` | Shortcut Input → *Amount* (strips `$`) |
| 4 | **Text** → **Get Dictionary from Input** → **Set Variable** `Targets` | Paste the Targets line from `get-ids.sh` into the Text action. Remove any dots from names (`St. Louis` → `St Louis`): step 7 reads a dot as a path |
| 5 | **Choose from List** | Keys of `Targets` + `Skip`. Prompt: `Split Merchant – $Amount?` |
| 6 | **If** chosen = `Skip` | **Stop This Shortcut** |
| 7 | **Get Dictionary Value** | chosen key from `Targets` → `Target` |
| 8 | **Ask for Input** (Text) | "Description", default `Merchant` → `Desc` |
| 9 | **Ask for Input** (Number) | "Amount", default `Amount` → `Cost` |
| 10 | **If** `Target.type` is `group` | Body = [group, split equally](#request-bodies). No split menu |
| 11 | **Otherwise** (a friend) | **Choose from Menu** "Split how?":<br>`Split equally` → body = friend, split equally<br>`They owe full amount` → body = friend owes the full amount<br>then **End If** |
| 12 | **Get Contents of URL** | `POST https://secure.splitwise.com/api/v3.0/create_expense`<br>Header `Authorization: Bearer YOUR_KEY`<br>Request Body: JSON (step 10 or 11) → `Response` |
| 13 | **Get Dictionary Value** | `expenses` from `Response` → **Get First Item** → `id` |
| 14 | **If** `id` has any value | **Show Notification** `✅ Logged $Cost – Desc` |
| 15 | **Otherwise** | **Show Alert** with `errors` from `Response`; if empty, `error`; if that is empty too, "Splitwise did not confirm the expense. Check the Splitwise app before you try again." |

Check for the expense `id`, not for missing `errors`: a bad key returns
`{"error": "..."}` with no `errors` at all, and would look like a success.

### Request bodies

**Group, split equally** → [`examples/group-equal.json`](examples/group-equal.json)

```json
{ "cost": Cost, "description": Desc, "group_id": Target.id,
  "split_equally": true, "currency_code": "USD" }
```

**Friend, split equally** → [`examples/friend-equal.json`](examples/friend-equal.json)

Compute shares so they sum exactly to the cost:
- `TheirShare` = **Round** (Cost ÷ 2) to hundredths, *Always Round Down*
- `MyShare` = **Round** (Cost − TheirShare) to hundredths, so you take any odd cent

Send the amounts as Text, as in the examples.

```json
{ "cost": Cost, "description": Desc, "group_id": 0, "currency_code": "USD",
  "users__0__user_id": YOUR_ID,   "users__0__paid_share": Cost, "users__0__owed_share": MyShare,
  "users__1__user_id": Target.id, "users__1__paid_share": 0,    "users__1__owed_share": TheirShare }
```

**Friend owes the full amount** → [`examples/friend-owes-full.json`](examples/friend-owes-full.json)
Same as above with `MyShare = 0`, `TheirShare = Cost`.

> "They owe full amount" is for friends only. Inside a *group* it needs a member picker, which
> isn't built yet, so groups always split equally.

## Testing

```bash
python3 -m unittest discover -s tests -v
```

Runs offline against a mock Splitwise server. It needs no key and creates no expenses.

After changing `scripts/build_shortcut.py`, rebuild and sign the files in `dist/` (macOS only):

```bash
python3 scripts/build_shortcut.py
```

To check your key and IDs against the real API, run the expense call from a terminal. Edit the
example IDs first. **This creates a real expense** — delete it after:

```bash
curl -s -X POST https://secure.splitwise.com/api/v3.0/create_expense \
  -H "Authorization: Bearer $SPLITWISE_API_KEY" \
  -H "Content-Type: application/json" \
  -d @examples/group-equal.json | jq '{id: .expenses[0].id, errors, error}'
```

It worked only if `id` is not `null`.

## Caveats

- **Free accounts:** the Pro version won't work, because Splitwise only gives API access to Pro
  accounts. The free version works, within Splitwise's daily limit on expenses.
- **Authorized amount:** Wallet reports the tap amount — restaurant tips added later
  aren't included. Fix it in the Amount prompt, or in Splitwise.
- **Key in plain text (Pro version):** the API key sits in plain text inside the installed shortcut. Remove it
  before sharing the shortcut, and never commit an export of it.
- **Android / Google Pay:** no Wallet trigger. Use MacroDroid/Tasker on the Google
  Wallet notification, regex out merchant + amount, and send the same POST.

## API reference

- Docs: <https://dev.splitwise.com>
- `GET /get_current_user`, `GET /get_groups`, `GET /get_friends`, `POST /create_expense`
