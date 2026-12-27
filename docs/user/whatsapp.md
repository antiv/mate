---
title: WhatsApp
summary: Let people talk to an agent on WhatsApp through your own Meta app and business number (WhatsApp Cloud API).
audience: user
order: 97
covers:
  - server/whatsapp_routes.py
  - shared/utils/channels/whatsapp.py
---

# WhatsApp

Connect an agent to a WhatsApp business number and people can message it on WhatsApp.
MATE uses Meta's **WhatsApp Cloud API**. The Meta Business account, the app and the
number are yours; MATE needs three values from them, and Meta needs two from MATE.

You need MATE's public address in `MATE_PUBLIC_URL`, an `https://` address Meta can
reach, and MATE must be able to reach `graph.facebook.com`.

## 1. Set up WhatsApp in Meta

1. In [Meta for Developers](https://developers.facebook.com/apps), create an app of
   type **Business** and add the **WhatsApp** product. Meta asks for, or creates, a
   Meta Business account and a WhatsApp Business account.
2. Under **WhatsApp → API Setup**, add your business phone number (or use Meta's test
   number to try it) and copy its **Phone number ID**.
3. Create a lasting access token: in **Business settings → System users**, add a system
   user, give it the app and the WhatsApp account with full control, and generate a
   token with the `whatsapp_business_messaging` and `whatsapp_business_management`
   permissions. The temporary token on API Setup expires within a day.
4. Under **App settings → Basic**, copy the **App secret**.

Meta reviews the business and the number's display name; until then the number may only
message a few test recipients. Meta charges by its own pricing.

## 2. Create the integration in MATE

1. Check the agent's **Allowed Roles** first. WhatsApp users get the `user` role, so the
   list must include `user`.
2. On the Integrations page, click **New Integration**, choose **WhatsApp**, the project
   and the root agent.
3. Enter the access token as the bot token, the **Phone number ID**, and the app
   secret as the signing secret.
4. Click **Create**. MATE asks Meta for the number with the token and shows its verified
   name and number. It then shows the **Callback URL** and **Verify token** to enter
   in Meta. **Setup** (the plug icon) in the integration's row shows them again.

If Meta refuses the token for that number, nothing is saved and the message says why.
A number connects to one integration on the whole installation.

## 3. Connect the webhook in Meta

1. In the app, under **WhatsApp → Configuration → Webhook**, click **Edit**, enter the
   Callback URL (`https://<your MATE>/integrations/whatsapp`) and the verify token, and
   click **Verify and save**. MATE answers Meta's check only for the verify token of an
   active integration.
2. Under **Webhook fields**, subscribe to **messages**.

One Meta app sends the updates of all its numbers to that one address. Each number can
be its own integration in MATE, with the same app secret.

Keep each Meta app in one MATE workspace. Whoever holds an app's secret can sign
updates for every number of that app, so an admin of one workspace could write
messages in the name of the people of another workspace's number of the same app. Give
each workspace its own Meta app.

## What people see

- Each person's chat with the number is one conversation, and every text message goes to
  the agent.
- **Cards** come as their own message. Up to three message buttons are reply buttons;
  four to ten are a list behind a **Choose** button. A tap works as if the person typed
  the button's text. Link buttons become a line with the link. Button titles are cut
  to WhatsApp's 20 characters (24 in a list).
- **Long answers** are split into several messages.
- A photo, voice message or other kind of message is answered with "I can only read
  text messages here."
- `/memories` and `/forget` work as in Slack.
- **Hand-over:** an operator's answer is sent to the person as "Support team (a person
  from the team): ...".

Each WhatsApp user is a person of their own for the agent's memory and rate limits.

## The 24-hour window

WhatsApp lets a business answer only within 24 hours of the person's last message;
after that, only a template Meta approved goes through, which MATE doesn't send. The
agent answers a message at once, so this matters for two things.

An operator's answer written more than a day after the person last wrote is kept in the
conversation, but the **Handed over** page shows **Not delivered** under it, and why.
WhatsApp sometimes refuses an answer only after it took it, so this can appear a little
later.
When the person writes again, the window opens again.

The other is a request that waited for approval: the agent's answer is sent once it is
decided, and when that is too late, the request says **not delivered** on the
[Approvals](approvals.md#the-answer-in-a-channel) page.

## What MATE checks

Every update must carry Meta's signature made with the integration's app secret,
otherwise it is refused. A message Meta delivers twice is answered once. An integration
whose workspace is closed or suspended, or whose agent moved to another workspace, gets
no messages. Approval buttons are not sent to WhatsApp: outside the 24-hour window they
could not reach anyone.
