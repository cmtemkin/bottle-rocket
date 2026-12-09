# Bottle Rocket 🍼🚀

A talk-to-it baby log for Nanit.

Log bottles, nursing, diapers and pumping in your own Nanit app by talking to Claude or
ChatGPT: "35 ml bottle ten minutes ago", "dry diaper", "when was the last feed?"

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

3. **Add it to your assistant.**
   - **Claude:** claude.ai → Settings → Connectors → Add custom connector. Name it Nanit and
     paste the address.
   - **ChatGPT:** chatgpt.com → Settings → Apps & Connectors → turn on Developer mode →
     Create, paste the address, choose "No authentication".

   A connector added on the web also works in the phone app. Start a new chat and try
   "When was the last feed?"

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
- **Ounces or millilitres:** you pick when you sign in. To change it later, open your copy's
  home page, sign in again and press "Switch to ..." (or pick the other unit as you sign in).
  You can always say either unit when logging.
- **Mistakes:** tell the assistant "delete that last entry".
- **To stop using it,** delete the project in Vercel (Settings → Delete Project) and remove
  the connector from your assistant.

## Is my Nanit login safe?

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
