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
- **If it says the Nanit session has expired**, open your copy's home page and sign in again.
  The connector address stays the same.
- **Only you can sign in to your copy.** After the first sign-in it accepts only the same
  Nanit account.
- **Mistakes:** tell the assistant "delete that last entry".
- **To stop using it,** delete the project in Vercel (Settings → Delete Project) and remove
  the connector from your assistant.

How it works, the command-line tool and everything else: [TECHNICAL.md](TECHNICAL.md).
