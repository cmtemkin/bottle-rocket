# Bottle Rocket 🍼🚀

A talk-to-it baby log for Nanit: use Nanit with Claude, ChatGPT or any assistant that takes an
MCP connector.

Log bottles, nursing, diapers, pumping, naps, solids and medications in your own Nanit app by
talking to Claude or ChatGPT: "35 ml bottle ten minutes ago", "dry diaper", "napped 40 minutes
in the car", "when was the last feed?"

More about it, with examples: [charlie-temkin.com/build/bottle-rocket](https://www.charlie-temkin.com/build/bottle-rocket).

You run your own private copy. It talks only to Nanit and to the assistant you connect; nobody
else, including the person who shared this with you, can see your baby's log.

Not affiliated with Nanit. Nanit has no official way for other apps to do this, so it can stop
working when Nanit changes something. Use it at your own risk.

## Set it up (about 10 minutes, free)

You need a Nanit account that can add care logs, and a free [GitHub](https://github.com/signup)
account.

1. **Make your copy.** Click the button and sign in to Vercel with GitHub (the free "Hobby"
   plan is enough). Press **Create**, then **Add** next to "Blob Store" and **Create Blob
   Store** (leave it on Private: that is where your copy keeps your Nanit sign-in), then
   **Deploy**. Vercel may ask you to confirm it is you along the way.

   [![Deploy with Vercel](https://vercel.com/button)](https://vercel.com/new/clone?repository-url=https%3A%2F%2Fgithub.com%2Fcmtemkin%2Fbottle-rocket&project-name=bottle-rocket&repository-name=bottle-rocket&stores=%5B%7B%22type%22%3A%22blob%22%2C%22access%22%3A%22private%22%7D%5D)

2. **Connect your Nanit account.** When Vercel says it is done, press **Visit** (or open the
   address it shows, which ends in `.vercel.app`). Sign in with your Nanit email and password,
   then type the code Nanit texts you. The page then shows your **connector address**.

   | Sign in | Type the texted code | Copy your connector address |
   | --- | --- | --- |
   | ![Sign-in form](docs/setup-1-sign-in.png) | ![Code step](docs/setup-2-code.png) | ![Connected page](docs/setup-3-connected.png) |

   (Pictures from a demo copy; the address shown is made up.)

3. **Add it to your assistant.**
   - **Claude:** claude.ai → Settings → Connectors → Add custom connector. Name it Nanit and
     paste the address.
   - **ChatGPT:** chatgpt.com → Settings → Apps & Connectors → turn on Developer mode →
     Create, paste the address, choose "No authentication".

   - **Meta Muse:** Muse has no "add connector" form. Ask it in chat:
     "Connect to my remote MCP server over HTTP at this address, no authentication", paste
     the address, and ask it to save the connector for future chats.

   A connector added on the web also works in the phone app. Start a new chat and try
   "When was the last feed?"

## Add Siri (optional)

After setting up, your copy's page has an **Add it to Siri** section with two shortcuts:
"Hey Siri, Log Baby" (then say what happened) and "Hey Siri, Baby Summary". Open the page on
your iPhone, tap a shortcut, choose Add Shortcut, and paste the address and voice token the
page shows when the shortcut asks for them.

Siri handles bottles, nursing and diapers. Naps, solids, pumping and medications go through
Claude or ChatGPT.

## Good to know

- **Your password** is sent to Nanit to sign in and is not saved. Your copy keeps the sign-in
  Nanit gives back, in storage only your Vercel account can open.
- **The connector address is a password.** Anyone who has it can read and change the log.
  Share it only with your partner.
- **If it says the Nanit session has expired, or you change your Nanit password,** open your
  copy's home page and sign in again (with the texted code, if Nanit asks). The connector
  address stays the same, so nothing changes in Claude or ChatGPT.
- **Only your family can sign in to your copy.** After the first sign-in it accepts only that
  Nanit account, or one that shares the same baby (a changed email, or the other parent).
- **Mistakes:** tell the assistant "delete that last entry".
- **To stop using it,** delete the project in Vercel (Settings → Delete Project) and remove
  the connector from your assistant.

## What you can log

| Say something like | What lands in Nanit |
| --- | --- |
| "35 ml bottle ten minutes ago", "3 oz of formula at 4:50" | Bottle feed |
| "Nursed left side 12 minutes", "nursed both sides from midnight to 12:11" | Nursing |
| "Wet diaper", "dirty diaper", "dry diaper" | Diaper change |
| "Pumped 15 minutes, 60 ml left and 45 right" | Pumping |
| "Napped 40 minutes in the car", "slept from 1:15 to 2:30" | Sleep (the camera still logs crib sleep itself) |
| "Had half a banana and some oatmeal, loved it" | Solids, with the food as the note |
| "Gave Tylenol, 2.5 ml", "one Vitamin D drop" | Medication, with the dose |

You can also ask "when was the last feed?", "how is today going?", ask for an export for the
pediatrician, or have an entry deleted.

**Medications** come from the same list the Nanit app offers (about 100 common ones, such as
Tylenol, Motrin, Mylicon and Vitamin D drops) plus any custom ones you have added.

- If what you say matches several ("ibuprofen" is Advil, Motrin and others), the assistant
  asks which one.
- If it is not in the list, the assistant asks whether to add it as a custom medication.
  Say yes only if you mean it: a custom medication stays in your Nanit list, and it can only
  be removed in the Nanit app.
- Doses are stored in ml, drops, tsp, oz, tablets, applications or sprays. Nanit does not take
  mg, so a dose in mg is kept as a note.
- The assistant records the dose you say. It never works one out or suggests one.

## Change ounces or millilitres

You pick the unit when you first sign in. To change it later:

1. Open your copy's home page (the address ending in `.vercel.app`).
2. Sign in with your Nanit email and password, and the texted code.
3. Under **Bottle amounts**, press **Switch to millilitres** (or **Switch to ounces**).

It takes effect within a minute, and nothing changes in Claude or ChatGPT. This only sets how
amounts are read back to you. When logging you can always say either unit ("3 ounces",
"90 ml"), and Nanit stores the same thing.

## Update to the latest version

Your copy does not update by itself. When Bottle Rocket gets new features or a fix (for
example after Nanit changes something), update your copy like this:

1. Go to github.com and open your own `bottle-rocket` repository (Vercel made it in your
   account when you set up).
2. Open the **Actions** tab. If GitHub asks, press the button to enable workflows.
3. Choose **Update Bottle Rocket** on the left, then **Run workflow** → **Run workflow**.

After about two minutes your copy is running the latest version. Your connector address, your
Nanit sign-in and your settings all stay the same, so there is nothing to redo in Claude or
ChatGPT. If the assistant does not offer a new feature afterwards, start a new chat, or turn
the connector off and on.

Updating copies the current public code from
[cmtemkin/bottle-rocket](https://github.com/cmtemkin/bottle-rocket) into your repository, so you are trusting
that code again each time you update. You can read what changed there first.

If your repository has no **Update Bottle Rocket** action (copies made before it existed), the
simple way is to set up a fresh copy with the Deploy button, add its new connector address to
your assistant, and delete the old project in Vercel.

## Is my Nanit login safe?

- **Can someone open my copy's page and get the connector address?** No. Anyone who finds
  the page sees only the sign-in form. The address is shown only after a successful sign-in
  with your Nanit email, password and the code texted to your phone, and the page does not
  keep it on screen after you close it. Until you have signed in the first time, the copy
  belongs to nobody, so do step 2 right after step 1.

- **You never give your password to anyone else.** You type it into your own copy, running in
  your own Vercel account. It is sent to Nanit over an encrypted connection to sign in, and
  it is not saved or written to any log.
- **What is saved** is the sign-in Nanit hands back (like staying logged in on a phone), in
  private storage that only your Vercel account can open. Nanit still texts you a code to
  sign in, so the password alone is not enough to get in.
- **Only your family can use your copy's sign-in page.** After the first sign-in it refuses
  any Nanit account that does not share your baby, and it slows down repeated wrong guesses.
- **The code is public**, so you or anyone you trust can read exactly what it does. Your copy
  only changes if you update it yourself.
- **What you are trusting:** this code, Vercel (which hosts your copy) and the assistant you
  connect. The person who shared this with you has no access to your copy.
- **Protect two things:** your Vercel/GitHub login (turn on two-step sign-in), and the
  connector address. If the address ever leaks, delete the project in Vercel and deploy a
  fresh copy; signing out of all devices in the Nanit app also ends the saved sign-in.

## Credits

Nanit has no official API. The way this project signs in to Nanit and reads the care log is
adapted from **[ha-nanit](https://github.com/wealthystudent/ha-nanit)** by wealthystudent (the
`aionanit` client, MIT License). The idea of writing care log entries follows
**jrackerby/nanit**, a fork of ha-nanit that added diary write actions. Thank you to both.
Details are in [NOTICE.md](NOTICE.md) and [LICENSE](LICENSE).

This is an unofficial tool. It is not affiliated with or endorsed by Nanit.

How it works, the command-line tool and everything else: [TECHNICAL.md](TECHNICAL.md).
