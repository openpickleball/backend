# Hand a club over to its real owner

What staff do when somebody writes that a club on OPEN is theirs and another person made it ([ADR 0171](../adr/0171-players-report-clubs-and-moderators-act-on-them.md), issue #927). Anyone with a verified email address can create a club with any name, often a member who means well. A handover keeps the club's members, OPEN Code, picture, and matches together.

These steps give a person control of a club, so a wrong step is an access mistake. Take them in order, and do every check.

- A handover changes only who the club's admins are. It does not verify the club: its page still says that OPEN has not verified it. It changes no match, no rating, no organizer, and no application.
- Only staff decide. Staff then change the admins in OPEN's admin, or a current admin who agrees does it in the app. You need to be a superuser for the steps in the admin. Staff who are an admin of the club leave it to somebody else.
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

- **Email:** an answer from an address at the club's own domain that names the OPEN Code of the person to add. An address at a free mail service is not one.
- **Website or social account:** a code from OPEN, posted by the club itself: on a page of its website, or in a post by its official social account. A comment, a review, a forum, or a guestbook does not count, because anybody can write there.
- **Document:** only for a club with no website and no official social account. A lease, a court permit, or a registration that names both the club and the person, with everything else blacked out. The name must match the player who becomes the admin.

Knowing the club, a business card, or a photo is not enough alone. Without proof, nothing changes unless the current admins agree.

## The last day for an answer

Every email that asks for something has a last day, except email 7. Write it in the email and in the note. It is 14 days after you send the email, unless you have a reason for another date. Current admins always get 14 days. Asking again for the same thing does not move the last day.

| You wait for | Nothing usable came by the last day |
| --- | --- |
| The account (email 1), or the code from its login address (email 2a) | Nothing changes |
| Proof (emails 1, 2b, and 2c) | There is no proof |
| A current admin, when there is proof (email 3) | Hand it over |
| A current admin, when there is no proof (email 4) | Nothing changes |
| The proof of an admin who objects (email 5) | They cannot prove it |
| The owner's answers (email 6) | Nothing changes |

**"Nothing changes" always means:** write the decision and its date in the note, send email 8 to the person who asked and email 9 to each admin you wrote to, and go to step 9.

## The steps

"The owner" below is the person who asks. Until step 5 is done, that is only what they say.

### 1. Open a note and look at the club

1. Put every email about this request under one label or folder, in both mailboxes (info@openpb.org and security@openpb.org). Name it with the club's OPEN Code and the date of the request, such as "{code} 2027-01-05". Do the same with each new email. Step 9 deletes what is there.
2. Open a note with the same name in the project's private records, not on GitHub. It holds the kind of proof, each last day, the decision and its date, and the date to delete the emails. Write no name, address, or detail of the proof in it. The admin stores no reason for a change of admins, so this note is the only record of why.
3. In the admin, open Clubs, search for the OPEN Code (the admin calls it "Public code"), and open the club. Each row under "Club roles" is one admin, by login address. "Taken down at" has a date if a moderator took the club down. A moderator who is not a superuser does not see the admins.
4. Was the club made to mislead people, for example to collect another club's players? Then there is no handover. A moderator takes it down: in the list of Clubs, select it, type a reason without the club's name, and run "Take down selected clubs". Write the decision in the note, send email 8 to the person who asks, and go to step 9. The admins get OPEN's own email, so do not send them email 9. If the club was made in good faith, go on. If you find out later that it was not, come back here.

**Check:** the note has the OPEN Code of the club you opened, and no name.

### 2. Ask for what you need

Send **email 1**. When the account is there, go on with step 3.

### 3. Check the account and the proof

The account checks are for everybody. Only the proof can be missing. Make a new code for each check, and never use one twice:

```bash
openssl rand -hex 6
```

**The account:**

1. In the admin, open Players, search for the OPEN Code they gave, and open the player. "Account" must show exactly the login address they gave. If it does not, ask once more for the right one.
2. Send a code to that login address with **email 2a**. The code must come back from there. A sender's address can be faked, and a code cannot.

**The proof:**

1. Find the club's website or social account yourself, for example through a search engine, the town's website, or the place where it plays. Never use a link or an address from the email. A domain or account that you find only in the email proves nothing.
2. Check what they gave:
   - **Email:** send a code to the address at the club's domain with **email 2b**. The answer must come from there with the code, and name the OPEN Code of the person to add. Compare that with the request. If it is missing or another one, it is no proof. The person at that address may not know who wrote to us.
   - **Website or social account:** send a code with **email 2c**, only to the login address that you checked, so that nobody else can post it. When they say it is there, open the page that you found yourself, and read the code on it. The club itself must have posted it, not a visitor.
   - **Document:** it must name the club and the person. Compare the name with the one from email 1 and with "Display name" on the player's page, which can be a first name and an initial. If one does not match, it is no proof. Do not use "Reveal personal data". If the document shows more than it needs to, such as a home address or an ID number, delete it at once, also from the trash, and ask for a new copy.

**Check:** the player's page matches, and the code came back from the login address. Write in the note which proof holds, or that there is none.

### 4. Write to the current admins

Send **email 3** to the address of each row under "Club roles", with a new code in each. If there is no proof, send **email 4** instead. Write to each admin separately: in one email they would see each other's addresses.

If the club has no admin, there is nobody to write to. With proof, write the decision and its date in the note, and go on with step 6. Without proof, nothing changes.

**Check:** each email went to one person, and says nothing about the person who asks unless they gave permission.

### 5. Decide

An answer counts as "agrees" only when it has the code from your email in it. An objection needs no code, because it only asks for more care.

| Answer | With proof | Without proof |
| --- | --- | --- |
| Every admin agrees | Hand it over | Hand it over |
| An admin says the club is not theirs | Counts as "agrees" | Ask if they agree that the owner becomes its admin. Only a yes counts |
| An admin does not answer | Counts as "agrees" | Nothing changes |
| An admin objects | Ask for the same proof, below | Nothing changes |

**An objection.** Send **email 5**, with a new code, to the admin's address under "Club roles". Never send it to the address that the objection came from, if that is another one. Proof without that code in the answer does not count as theirs. Open the player with the OPEN Code they give. "Account" must show exactly the address under "Club roles". If it does not, it is no proof. Then check the proof as in step 3, for that player:

- They cannot prove it: hand it over.
- They prove it, and so did the owner: ask the maintainer, and wait. Change nothing and send no email 8 or 9 until the maintainer decides. Write that decision in the note.

"Hand it over" means: go on with step 6.

**Check:** the decision and its date are in the note.

### 6. Prepare the owner

Send **email 6**. It asks:

1. **Is two-factor on?** The admin does not show it, so you have to ask. Without it, the new admin cannot do anything for the club. **Step 7 waits until they say it is on.**
2. **Do they agree that the current admins can see their name and OPEN Code in the app?** One who stays sees it from then on, and one who goes may see it between the two saves in step 7. If the owner does not agree, nothing changes.
3. **May the current admins stay?** They stay an admin only if the owner agrees. Their membership of the club stays either way. Leave this question and the one before out when the club has no admin.
4. **Which club, if they made a second one?** OPEN cannot merge clubs, so they pick one. The OPEN Code, members, home club choices, picture, admins, permissions for organizers and apps, events, and matches of each club stay with that club.
   - Before you ask, open the second club in the admin. The owner's login address must be under its "Club roles", or it is not theirs to give up: leave the question out and go on. If it has other admins too, ask the maintainer.
   - If they keep the second one, there is no handover. Write the decision in the note, send email 9 to the admins of the other club, and go to step 9.

**Check:** the owner wrote that two-factor is on, agreed that the current admins can see their name and OPEN Code if the club has any, and answered every question you asked.

### 7. Change the admins

If a current admin objects after the decision and before the change, handle that first, as in step 5, unless they already failed to prove it and send no new proof.

Add the new admin first. In the app, the new admin and the other admins can see each other's name and OPEN Code, so when the old admin goes, do both saves right after each other.

1. In the admin, open the club. Compare "Club roles" with the admins you wrote to. Did somebody become an admin since then? With proof, go on: they get no time of their own, and are treated like the other current admins. Without proof, stop and send them email 4 first, because every admin must agree.
2. Under "Club roles", click "Add another Club role".
3. In the new row, open the empty "Account" list, type the owner's login address, and choose exactly that address. Set "Role" to "Admin", because it starts empty. Never change the account on a row that is there already, and do not use the pencil or plus signs beside it: they change or make an account.
4. Save with "Save and continue editing".

   **Check:** the new row shows the owner's login address, and the old rows are still there. "Please correct the error below." means that nothing was saved. If it also says "An admin needs an active account with a verified email address.", the owner has to verify their login address in the app first.
5. If a current admin goes, tick "Delete?" on their row, and save again.

   **Check:** the owner's row is still there, and the right row is gone. OPEN does not stop you from removing the last admin.
6. If the owner gave up a second club, a moderator takes it down now, as in step 1. OPEN emails its admins about it.

OPEN sends its own emails at each save. An add tells the admins who were there before, and not the new one. A removal tells the removed admin and everybody who is still an admin, the new one too. Invites that the removed admin sent do not work while that person is not an admin. They end 7 days after they were sent.

If the club is taken down, the new admin cannot change it until a moderator puts it back: in the list of Clubs, select it, type a reason without the club's name, and run "Put back selected clubs".

**The other way.** A current admin who agrees can do it in the app, if the owner gave permission to share their login address. The admin invites that address, the owner accepts, and then the admin chooses "Leave". The app refuses the last step until the owner has two-factor on. It does not work while the club is taken down. Look at "Club roles" afterwards.

### 8. Tell both

Send **email 7** to the new admin and **email 10** to each admin from before, also one who was added since step 4.

The app has no list of open invites yet, and it does not show which apps may use the club's name. So check both yourself:

- **Apps:** the number in the address of the club's page in the admin is its row number. Open Club application grants and add `?club__id__exact=` and that number to the address. The list shows only the client ID of each app. Open Partner applications, and find the name beside the same client ID. Name the apps in email 7. If the new admin answers that one should not be there, open its row in Club application grants and delete it. That stops the app from using the club's name for new matches, and OPEN emails the club's admins about it.
- **Invites:** look at "Club roles" once more after 7 days. An invite from an admin who stays can still add somebody until then. If there is a new row, ask the new admin if they expected it.

If the new admin wants another name and the app refuses it, because an event or a match names the club, a moderator renames it: in the list of Clubs, select it, type the new name and a reason without the club's name, and run "Rename the selected club". After that, its admins cannot change the name.

**Check:** the new admin answers that they can open "Manage admins" for the club in the app. If they do not answer, write that in the note. Nothing else waits for it.

### 9. Delete the emails after 90 days

1. Write in the note the date 90 days after the decision. This is also for a request that ended with no change.
2. On that day, look in both mailboxes for emails of this request that are not under its label yet: search for the OPEN Code and for each address under the label, in sent emails and drafts too. Leave emails of another request about the same club.
3. Delete everything under the label in both mailboxes, then empty the trash in both. It is fine to empty all of it. Delete forwarded copies and downloaded files on every device that had them.
4. Write in the note that it is done. The note can stay, since it names nobody.

**Check:** in both mailboxes, this request's label and the trash are empty, and the same searches find nothing from this request.

**An objection within the 90 days** is handled as in step 5. Delete nothing until the new decision. If the admin who objects was removed, their address is in this request's emails. If they cannot prove it, the new admin stays. If they prove it, ask the maintainer. A new decision starts a new 90 days.

## If something went wrong

- **The wrong account was added:** remove its row at once, and save. The person may have seen the names of the other admins, so follow [incident response](../security/incident-response.md).
- **The last admin was removed:** add the right account as in step 7. Nothing else of the club is lost.
- **The wrong admin was removed:** add them again as in step 7. Invites that they sent before work again until they end, 7 days after they were sent. Look at "Club roles" once more after 7 days.
- **The handover was a mistake:** add the admin from before, then remove the new one, and write to both. Changes that the new admin made to the club stay, so look at its name, city, organizers, and picture. Invites that the admin from before sent work again until they end, so look at "Club roles" once more after 7 days.

## The emails

Replace every `{placeholder}`. `{code}` is the club's OPEN Code, and `{check}` is a new code, made as in step 3. Words in square brackets at the start of a paragraph say when to use it: leave them out. Leave out a paragraph in square brackets when it does not apply.

### Email 1: to the person who asks, what OPEN needs

> Subject: Club {code} on OPEN
>
> Hello,
>
> Thank you for writing about club {code}. To look at this, we need the following by {date}:
>
> 1. Your name, the email address you sign in to OPEN with, and your own OPEN Code. It starts with P. If you have no account yet, create one in the app and verify your email address.
> 2. Proof that you run the club. One of these is enough:
>    - An email address at the club's own domain. Tell us the address, and we will send a code to it. The answer from there must name your OPEN Code.
>    - The club's website or its official social account. We will send you a code that the club posts there.
>    - Only if the club has neither: a document that names both the club and you, such as a lease, a court permit, or a registration. Black out everything else before you send it.
> 3. Did you create another club on OPEN for the same club? If so, send us its OPEN Code.
> 4. May we tell the club's current admins your name and your sign-in address? You can say no, and that does not change what we decide. If you become an admin, the club's other admins can see your name and OPEN Code in the app, whatever you answer here.
>
> We may also write to the club's current admins. We cannot tell you who they are. We have not decided anything yet.
>
> To manage a club, you also need two-factor authentication on your OPEN account. You can turn it on now, in the app under Settings, Password and security. OPEN then sends you an email that the way you sign in changed. That is expected.
>
> We use what you send us only for this question, and delete it 90 days after the decision.
>
> The OPEN team

### Email 2a: a code to the login address

> Subject: Code for club {code} on OPEN
>
> Hello,
>
> Somebody asked to become an admin of club {code} on OPEN, and gave this address as their sign-in address. If that was you, answer this email from this address by {date}, and leave this code in your answer: {check}
>
> If it was not you, do not send the code to anybody. You can ignore this email.
>
> The OPEN team

### Email 2b: a code to an address at the club's domain

Do not write who asked, even when you are asked.

> Subject: Who manages club {code} on OPEN
>
> Hello,
>
> Somebody told us that they run club {code} on OPEN, the Open Pickleball Evaluation Network, and gave this address as the club's own. They ask to be the one who manages it there. An admin can change the club's page, and decides who else manages it and which organizers can use its name.
>
> If the club wants this, answer from this address by {date} with both of these:
>
> - this code: {check}
> - the OPEN Code of the person who should be the admin. It starts with P. Ask that person for it.
>
> Your answer counts as the club's support for that person. If you do not know about this, or the club does not want it, do not send the code to anybody. You can ignore this email, or tell us.
>
> The OPEN team

### Email 2c: a code to post

> Subject: Code for club {code} on OPEN
>
> Hello,
>
> Please have the club post this code: {check}
>
> It must be on a page of the club's website, or in a post by its official social account. A comment, a review, a forum, or a guestbook does not count. Do not give the code to anybody outside the club.
>
> Then answer this email by {date} and tell us where it is. You can remove it when we write that we have seen it.
>
> The OPEN team

### Email 3: to a current admin, when there is proof

Use only one of the two paragraphs about who wrote.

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
> [Without permission:] We cannot tell you who wrote to us.
>
> [With permission:] The person allows us to tell you who they are: {name}, {address}.
>
> The OPEN team

### Email 4: to a current admin, when there is no proof

Use only one of the two paragraphs about who wrote.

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
> [Without permission:] We cannot tell you who wrote to us.
>
> [With permission:] The person allows us to tell you who they are: {name}, {address}.
>
> The OPEN team

### Email 5: to a current admin who objects

> Subject: Club {code} on OPEN
>
> Hello,
>
> We got an answer in your name that you do not agree with the change of club {code}. We now ask you for the same proof that we ask of everybody. Please answer this email by {date}, and leave this code in your answer: {check}
>
> Send us your name, your own OPEN Code (it starts with P), and one of these:
>
> - An email address at the club's own domain. Tell us the address, and we will send a code to it. The answer from there must name your OPEN Code.
> - The club's website or its official social account. We will send you a code that the club posts there.
> - Only if the club has neither: a document that names both the club and you, such as a lease, a court permit, or a registration. Black out everything else before you send it.
>
> Then we decide. If we do not hear from you by {date}, we decide with the proof we have. Nothing changes before that. If you did not object, tell us.
>
> We use what you send us only for this question, and delete it 90 days after the decision.
>
> The OPEN team

### Email 6: to the owner, before the change

> Subject: Club {code} on OPEN
>
> Hello,
>
> We can make you an admin of club {code}. Please answer these by {date}. If we do not hear from you, or two-factor authentication is not on by then, nothing changes.
>
> - Is two-factor authentication on for your OPEN account? Without it, you cannot manage the club. It is in the app under Settings, Password and security.
> - [In the app, all admins of a club see each other's name and OPEN Code. An admin who stays can see yours from then on, and one who goes may see it for a moment during the change. Do you agree to that? If not, tell us, and nothing changes.]
> - [May the club's current admins stay admins next to you? If you say no, they stop being admins. If they are members of the club, they stay members.]
> - [You also created club {second code}. We cannot merge two clubs, so please choose one. Each club keeps its own OPEN Code, members, picture, admins, events, and matches, and players who chose it as their home club do not move. If you choose {code}, we take the page of {second code} down: other players can no longer open it or choose it, and organizers and apps can no longer name it on new events and matches. If you choose {second code}, we do not change {code}.]
>
> When the change is made, you may get an automatic email that an admin was removed from the club. That is part of it.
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

Use the paragraph that fits, or none.

> Subject: Club {code} on OPEN
>
> Hello,
>
> We looked at your question about club {code}. We will not make you an admin of it.
>
> [No proof:] We did not get proof that we can use. If you have it later, write to us again.
>
> [No answer, or no two-factor:] We did not get what we asked you for in time. When you have it, write to us again.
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

Use only the paragraphs that fit.

> Subject: Club {code} on OPEN
>
> Hello,
>
> [Got email 3 or 4:] The person we wrote to you about is now an admin of club {code}.
>
> [Added since then:] A person showed us proof that they run club {code}. They are now an admin of it.
>
> [Stays:] You are still an admin too.
>
> [Goes:] You are no longer an admin of it. If you are a member of the club, you still are. Invites that you sent no longer work.
>
> You got automatic emails from OPEN about this change. You do not have to change your password because of them.
>
> No match and no rating changed. If you think this is a mistake, answer this email. We delete our emails about this 90 days after the decision.
>
> Thank you for looking after the club on OPEN.
>
> The OPEN team
