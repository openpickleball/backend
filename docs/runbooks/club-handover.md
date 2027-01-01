# Hand a club over to its real owner

What staff do when somebody writes that a club on OPEN is theirs and another person made it ([ADR 0171](../adr/0171-players-report-clubs-and-moderators-act-on-them.md), issue #927). Anyone with a verified email address can create a club with any name, often a member who means well. A handover keeps the club's members, OPEN Code, picture, and matches together.

These steps give a person control of a club, so a wrong step is an access mistake. Take them in order, and do every check.

- A handover changes only who the club's admins are. It does not verify the club: its page still says that OPEN has not verified it. It changes no match, no rating, no organizer, and no application.
- Only staff do this. You need to be a superuser for the steps in the admin. Staff who are an admin of the club leave it to somebody else.
- If the admin asks you for a passkey, see [Require a passkey for staff in the admin](../runbook.md#require-a-passkey-for-staff-in-the-admin).

## Never

- Never tell the person who asks who a current admin is, or an admin's address, not even a hint such as "a member of yours".
- Never give a current admin the name, address, or proof of the person who asks without that person's permission.
- Never say that somebody reported the club, or that nobody did. This is also true when you are asked.
- Never promise a handover, or a date for one.
- Never write from your own address. Send and read every email at info@openpb.org, the help address in the app. Answers can also come to security@openpb.org.
- Never put a name, an address, or proof in an issue, a pull request, a chat, or a reason in the admin. In an email subject, use the club's OPEN Code, never its name.

## What counts as proof

One of these is enough:

- **Email:** an address at the club's own domain. An address at a free mail service is not one.
- **Website or social account:** a code from OPEN, posted on the club's website or its official social account.
- **Document:** only for a club with no website and no official social account. A lease, a court permit, or a registration that names both the club and the person, with everything else blacked out.

Knowing the club, a business card, or a photo is not enough alone. Without proof, nothing changes unless the current admins agree.

## The steps

"The owner" below is the person who asks. Until step 5 is done, that is only what they say.

### 1. Open a note and look at the club

1. Open a note in the project's private records, not on GitHub. It holds the club's OPEN Code, the date of the request, the kind of proof, the decision and its date, and the date to delete the emails. Write no name, address, or detail of the proof in it. The admin stores no reason for a change of admins, so this note is the only record of why.
2. In the admin, open Clubs, search for the OPEN Code (the admin calls it "Public code"), and open the club. Each row under "Club roles" is one admin, by login address. "Taken down at" has a date if a moderator took the club down. A moderator who is not a superuser does not see the admins.
3. Was the club made to mislead people, for example to collect another club's players? Then there is no handover. A moderator takes it down: in the list of Clubs, select it, type a reason without the club's name, and run "Take down selected clubs". Send email 8 to the person who asks, and go to step 9. If it was made in good faith, go on.

**Check:** the note has the OPEN Code of the club you opened, and no name.

### 2. Ask for what you need

Send **email 1**. Use 14 days from today as the date in it, unless you have a reason for another one. If no usable proof has come by then, decide whether to ask the current admins anyway (step 4, email 4), or to end it with email 8.

### 3. Check the proof and the account

Make a new code for each check, and never use one twice:

```bash
openssl rand -hex 6
```

1. **Find the club's website or social account yourself,** for example through a search engine, the town's website, or the place where it plays. Never use a link or an address from the email. A domain or account that you find only in the email proves nothing.
2. **Check the proof:**
   - **Email:** a sender's address can be faked. Send a code to the address at the club's domain with **email 2**. The code must come back from there.
   - **Website or social account:** send a code with **email 2**. When they say it is there, open the page that you found yourself, and read the code on it.
   - **Document:** it must name the club and the person. If it shows more, such as a home address or an ID number, delete it at once, also from the trash, and ask for a new copy.
3. **Check the account.** In the admin, open Players, search for the OPEN Code they gave, and open the player. "Account" must show exactly the login address they gave.
4. **Check that the login address is theirs.** Send a code to it with **email 2**, unless it is the address that proved the club. The code must come back from there.

**Check:** all three hold before you go on: the proof, the match on the player's page, and the code from the login address. Write the kind of proof in the note.

### 4. Write to the current admins

1. Send **email 3** to the address of each row under "Club roles", with a new code in each. If there is no proof, send **email 4** instead. Write to each admin separately: in one email they would see each other's addresses.
2. Write the last day in the note. It is 14 days after the email.

If the club has no admin, there is nobody to write to. Go on with step 5 and decide on the proof.

**Check:** each email went to one person, and says nothing about the person who asks unless they gave permission.

### 5. Decide

Count an answer as "agrees" only when it has the code from your email in it.

| Answer | With proof | Without proof |
| --- | --- | --- |
| Every admin agrees | Hand it over | Hand it over |
| An admin says the club is not theirs | Counts as "agrees" | Ask if they agree that the owner becomes its admin. Only a yes counts |
| No answer by the last day | Hand it over | Nothing changes |
| One admin objects | Ask for the same proof, below | Nothing changes |

**An objection.** Send **email 5** to the admin who objects, and check what comes back as in step 3. Then:

- They cannot prove it, and the owner did: hand it over.
- They prove it, and the owner did not: nothing changes.
- Neither can prove it: nothing changes.
- Both prove it: nothing changes until the maintainer decides. Ask the maintainer.

If nothing changes, send **email 8** to the person who asked, and **email 9** to each admin you wrote to. Then go to step 9.

**Check:** the decision and its date are in the note.

### 6. Prepare the owner

Send **email 6**. Wait for the answers to these:

1. **Is two-factor on?** The admin does not show it, so you have to ask. Without it, the new admin cannot do anything for the club.
2. **May the current admins stay?** They stay an admin only if the owner agrees. Their membership of the club stays either way.
3. **Did they make a second club?** OPEN cannot merge clubs, so they pick one. The OPEN Code, members, home club choices, picture, admins, permissions for organizers and apps, events, and matches of each club stay with that club.
   - **They keep the club from the request:** first open the second one in the admin. The owner's login address must be under its "Club roles", or it is not theirs to give up. If it has other admins too, ask the maintainer. When the owner has said in writing that it can go, and step 7 is done, a moderator takes it down, as in step 1. OPEN sends its admins an email about it.
   - **They keep the second one:** there is no handover, and the other club stays as it is. Send email 9 to its admins, and go to step 9.

### 7. Change the admins

Add the new admin first. The new admin can see the name and OPEN Code of every other admin in the app, so when the old admin goes, do both saves right after each other.

1. In the admin, open the club. Under "Club roles", click "Add another Club role".
2. In the new row, open the empty "Account" list, type the owner's login address, and choose exactly that address. Set "Role" to "Admin", because it starts empty. Never change the account on a row that is there already, and do not use the pencil or plus signs beside it: they change or make an account.
3. Save with "Save and continue editing".

   **Check:** the new row shows the owner's login address, and the old rows are still there. "Please correct the error below." means that nothing was saved. If it also says "An admin needs an active account with a verified email address.", the owner has to verify their login address in the app first.
4. If a current admin goes, tick "Delete?" on their row, and save again.

   **Check:** the owner's row is still there, and the right row is gone. OPEN does not stop you from removing the last admin.

OPEN sends its own emails at each save. An add tells the admins who were there before, and not the new one. A removal tells the removed admin and everybody who is still an admin, the new one too. Invites that the removed admin sent stop working. They still count as open until they end, 7 days after they were sent.

If the club is taken down, the new admin cannot change it until a moderator puts it back: in the list of Clubs, select it, type a reason without the club's name, and run "Put back selected clubs".

**The other way.** A current admin who agrees can do it in the app, if the owner gave permission to share their login address. The admin invites that address, the owner accepts, and then the admin chooses "Leave". The app refuses the last step until the owner has two-factor on. Look at "Club roles" afterwards.

### 8. Tell both

Send **email 7** to the new admin and **email 10** to each admin from before.

The app has no list of open invites yet, and it does not show which apps may use the club's name. So check both yourself:

- **Apps:** the number in the address of the club's page in the admin is its row number. Open Club application grants and add `?club__id__exact=` and that number to the address. If there are any, name them in email 7.
- **Invites:** look at "Club roles" once more after 7 days. An invite from an admin who stays can still add somebody until then. If there is a new row, ask the new admin if they expected it.

If the new admin wants another name and the app refuses it, because an event or a match names the club, a moderator renames it: in the list of Clubs, select it, type the new name and a reason without the club's name, and run "Rename the selected club". After that, its admins cannot change the name.

**Check:** the new admin answers that they can open "Manage admins" for the club in the app.

### 9. Delete the emails after 90 days

1. Write the date of the decision in the note, and the date 90 days later. This is also for a request that ended with no change.
2. On that day, delete the whole conversation with everybody: received, sent, drafts, trash, forwarded copies, and downloaded files, in every mailbox and on every device that had them.
3. Write in the note that it is done. The note can stay, since it names nobody.

**Check:** a search for the club's OPEN Code in the mailbox finds nothing.

If somebody objects within the 90 days, handle it as in step 5. A new decision starts a new 90 days.

## If something went wrong

- **The wrong account was added:** remove its row at once, and save. The person may have seen the names of the other admins, so follow [incident response](../security/incident-response.md).
- **The last admin was removed:** add the right account as in step 7. Nothing else of the club is lost.
- **The wrong admin was removed:** add them again as in step 7. Invites that they sent before do not work again, so they send new ones.
- **The handover was a mistake:** add the admin from before, then remove the new one, and write to both. Changes that the new admin made to the club stay, so look at its name, city, organizers, and picture.

## The emails

Replace every `{placeholder}`. `{code}` is the club's OPEN Code, and `{check}` is the code from step 3. Leave out a paragraph in square brackets when it does not apply.

### Email 1: to the person who asks, what OPEN needs

> Subject: Club {code} on OPEN
>
> Hello,
>
> Thank you for writing about club {code}. To look at this, we need the following by {date}:
>
> 1. The email address you sign in to OPEN with, and your own OPEN Code. It starts with P. If you have no account yet, create one in the app and verify your email address.
> 2. Proof that you run the club. One of these is enough:
>    - An email address at the club's own domain. Tell us the address, and we will send a code to it.
>    - The club's website or its official social account. We will send you a code to post there.
>    - Only if the club has neither: a document that names both the club and you, such as a lease, a court permit, or a registration. Black out everything else before you send it.
> 3. Did you create another club on OPEN for the same club? If so, send us its OPEN Code.
> 4. May we give your name and your sign-in address to the club's current admins, if they ask who wrote to us? You can say no, and that does not change what we decide.
>
> We may also write to the club's current admins. We cannot tell you who they are. We have not decided anything yet.
>
> To manage a club, you also need two-factor authentication on your OPEN account. You can turn it on now, in the app under Settings, Password and security. OPEN then sends you an email that the way you sign in changed. That is expected.
>
> We use what you send us only for this question, and delete it 90 days after the decision.
>
> The OPEN team

### Email 2: a code

Use only the paragraph that fits.

> Subject: Code for club {code} on OPEN
>
> Hello,
>
> [To an address:] Somebody gave us this address in a question about club {code} on OPEN. If that was you, answer this email from this address, and leave this code in your answer: {check}
>
> [To post:] Please post this code on the club's website or its official social account, where anybody can see it: {check}. Then answer this email and tell us where it is. You can remove it when we write that we have seen it.
>
> If you did not write to us, ignore this email.
>
> The OPEN team

### Email 3: to a current admin, when there is proof

> Subject: Club {code} on OPEN
>
> Hello,
>
> You are an admin of club {code} on OPEN. A person wrote to us that they run this club, and has shown us proof. They would like to manage it on OPEN.
>
> Please answer by {date}, and leave this code in your answer: {check}
>
> - If you agree, we make them an admin of the club.
> - If you do not agree, tell us why. We will then ask you for proof that you run the club.
> - If the club is not yours, tell us that too.
>
> If we do not hear from you by {date}, we decide with the proof we have.
>
> If they become an admin, they decide whether you stay an admin too. They can see your name and your OPEN Code in the app while you are both admins. If you are a member of the club, you stay a member. No match and no rating changes.
>
> We cannot tell you more about who wrote to us. [They allow us to tell you that they are {name}, {address}.]
>
> The OPEN team

### Email 4: to a current admin, when there is no proof

> Subject: Club {code} on OPEN
>
> Hello,
>
> You are an admin of club {code} on OPEN. A person wrote to us that they run this club, and would like to manage it on OPEN. They have not shown us proof.
>
> Do you agree that we make them an admin of the club? If you do, answer by {date}, and leave this code in your answer: {check}
>
> If you do not agree, or do not answer, nothing changes.
>
> If they become an admin, they decide whether you stay an admin too. They can see your name and your OPEN Code in the app while you are both admins. If you are a member of the club, you stay a member. No match and no rating changes.
>
> We cannot tell you more about who wrote to us. [They allow us to tell you that they are {name}, {address}.]
>
> The OPEN team

### Email 5: to a current admin who objects

> Subject: Club {code} on OPEN
>
> Hello,
>
> Thank you for your answer. We now ask you for the same proof that we ask of everybody. Please send one of these by {date}:
>
> - An email address at the club's own domain. Tell us the address, and we will send a code to it.
> - The club's website or its official social account. We will send you a code to post there.
> - Only if the club has neither: a document that names both the club and you, such as a lease, a court permit, or a registration. Black out everything else before you send it.
>
> Then we decide. If we do not hear from you by {date}, we decide with the proof we have. Nothing changes before that.
>
> We use what you send us only for this question, and delete it 90 days after the decision.
>
> The OPEN team

### Email 6: to the owner, before the change

> Subject: Club {code} on OPEN
>
> Hello,
>
> We can now make you an admin of club {code}. Please answer these first:
>
> 1. Is two-factor authentication on for your OPEN account? Without it, you cannot manage the club. It is in the app under Settings, Password and security.
> 2. May the club's current admins stay admins next to you? If you say no, we remove them as admins. If they are members of the club, they stay members.
>
> [3. You also created club {second code}. We cannot merge two clubs, so please choose one. Each club keeps its own OPEN Code, members, picture, admins, events, and matches, and players who chose it as their home club do not move. If you choose {code}, we take the page of {second code} down: other players can no longer open it or choose it. If you choose {second code}, we do not change {code}.]
>
> When we make the change, you may get an automatic email that an admin was removed from the club. That is part of it.
>
> The OPEN team

### Email 7: to the new admin, after the change

> Subject: You are now an admin of club {code} on OPEN
>
> Hello,
>
> You are now an admin of club {code}. You find it in the app under Organize. Please do this today:
>
> 1. Open the club and choose "Manage admins". Remove anybody who should not be there.
> 2. Choose "Manage organizers". These organizers can use the club's name for their events and matches. Stop any that should not.
> 3. Look at the club's name, city, and picture.
> 4. Look at "Manage admins" again on {date in 7 days}. An invite that another admin sent before today can still add somebody until then.
>
> [These apps may also use the club's name: {apps}. Tell us if one of them should not.]
>
> Please answer this email when you can open "Manage admins".
>
> OPEN has not verified the club, and its page still says so. No match and no rating changed.
>
> The OPEN team

### Email 8: to the person who asked, when nothing changes

> Subject: Club {code} on OPEN
>
> Hello,
>
> We looked at your question about club {code}. We will not make you an admin of it.
>
> [We did not get proof that we can use. If you have it later, write to us again.]
>
> You can create a club of your own in the app, under Organize.
>
> We delete our emails about this 90 days from today.
>
> The OPEN team

### Email 9: to a current admin, when nothing changes

> Subject: Club {code} on OPEN
>
> Hello,
>
> We wrote to you about club {code}. Nothing changes: its admins stay as they are, and you do not have to do anything.
>
> We delete our emails about this 90 days from today.
>
> The OPEN team

### Email 10: to an admin from before, after the change

Use only the paragraph that fits.

> Subject: Club {code} on OPEN
>
> Hello,
>
> We made the person who runs club {code} an admin of it.
>
> [Stays:] You are still an admin too.
>
> [Goes:] You are no longer an admin of it. If you are a member of the club, you still are. Invites that you sent no longer work.
>
> You got automatic emails from OPEN about this change. You do not have to change your password because of them.
>
> No match and no rating changed. If you think this is a mistake, answer this email. We delete our emails about this 90 days after the decision.
>
> Thank you for adding the club to OPEN.
>
> The OPEN team
