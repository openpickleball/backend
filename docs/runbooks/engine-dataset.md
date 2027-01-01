# Give a volunteer an Engine Dataset

How the maintainer makes a de-identified copy of the counted matches for a volunteer who works on the rating engine or the rating spec ([ADR 0144](../adr/0144-de-identified-engine-dataset.md), issue #485).

A copy is personal data. Someone who knows a match can recognize it and follow its players. Never publish one, and never put one in a repository, issue, pull request, or chat.

## Before the first copy ever

1. ADR 0144 is accepted.
2. The Privacy Policy no longer says "No copy has been made yet" (in `openpickleball/frontend`, with the version raised there and in this repository).

## For each copy

1. **Approve the volunteer.** They work on the engine or the rating spec, and the maintainer approves them by name. If they had a copy before, they confirm in writing that it is gone first: an older copy next to a newer one shows who deleted their Account.
2. **Get the signed agreement** (below). Keep it with the project's private records, not on GitHub.
3. **Get their public key** for [age](https://age-encryption.org), a post-quantum one. You both need age 1.3.0 or later ([how to install it](offsite-backup-setup.md#3a-install-age)). On their own device, in a directory outside any repository, the volunteer makes a key pair, and keeps `engine-dataset-identity.txt`, the private key, to themselves:

   ```bash
   age-keygen -pq -o engine-dataset-identity.txt && age-keygen -y engine-dataset-identity.txt > engine-dataset-recipient.txt
   ```

   They send you `engine-dataset-recipient.txt`. Save it as `/tmp/engine-dataset-recipient.txt`, outside the repository. Refuse a key that does not start with `age1pq1`. The key is too long to read out, so they run `sha256sum < engine-dataset-recipient.txt`, you run `sha256sum < /tmp/engine-dataset-recipient.txt`, and you compare the results over a second channel, such as a call.
4. **Find two Account row ids** in the admin: the volunteer's and your own. An Account's id is the number in its admin URL. Both need an active OPEN Account, and yours must be a superuser.
5. **Run the export** from a checkout of the deployed commit, on an encrypted machine in the database's trusted sources ([data store access](data-store-access.md), section 1), never in an App Platform console, where the file would be hard to encrypt and remove. Remove the trusted source after. Unset every `PG*` environment variable first (`env | grep '^PG'` prints nothing), since one can send the command to another database. Name the production database on the command itself: without `DATABASE_URL`, it reads the database in your local `.env`, and can make a copy of made-up data without saying so. The other settings can stay local, since the export reads no encrypted field. The output path is outside the repository:

   ```bash
   DATABASE_URL='postgresql://open_app:<password>@<pg host>:25060/open?sslmode=require' DIRECT_DATABASE_URL= DATABASE_POOLED= uv run python manage.py export_engine_dataset --recipient 123 --approved-by 45 --output /tmp/engine-dataset.json
   ```

   It prints counts only. It refuses to replace a file, to write inside the repository, or to make a copy with fewer than 50 players who still have an Account. If a run is stopped or fails partway, delete the file it started, which may be empty, cut short, or whole, and run it again. That run's Audit Event may stay, for a copy nobody got. If it refuses because the path already exists, look at that file first. An empty file from a stopped run, or one that starts with `{"format_version": 2, "export_id"`, is an old or partial copy: delete it once you are sure nobody is still preparing it. Leave any other file alone and choose another path.
6. **Write the copy's id on the signed agreement.** It is the `export_id` at the start of the file (`head -c 90 /tmp/engine-dataset.json`). If the volunteer later deletes their Account, the agreement is the only record of who holds the copy.
7. **Encrypt it to the volunteer, then delete the plain file** at once:

   ```bash
   age -R /tmp/engine-dataset-recipient.txt -o /tmp/engine-dataset.json.age /tmp/engine-dataset.json && rm /tmp/engine-dataset.json
   ```

8. **Send the encrypted file** through a link that expires within a few days, never through GitHub. Once they have it, delete the upload and your own `/tmp/engine-dataset.json.age`.
9. **Tell them the date** it must be deleted by. It is `delete_by` in the export's Audit Event (90 days after the export, in UTC). Never write a real date inside the file.

## When the 90 days end

Ask the volunteer to confirm in writing that every copy is gone. If they still need the data, start again from step 1: a fresh export leaves out whoever may no longer be in it.

## If a copy leaks, or someone is identified

Treat it as a breach: [`docs/security/incident-response.md`](../security/incident-response.md). Each file holds an `export_id`. The `engine_dataset.export` Audit Event with the same id (`export`) says who it was made for.

## The agreement

One page, signed by each volunteer for each copy. No lawyer has reviewed it.

> **Agreement to use OPEN match data**
>
> OPEN is giving me a copy of match results so I can help test and improve its rating engine or rating spec. The names are taken out, but the copy is still personal data about real players, some of them aged 13 to 17.
>
> 1. I will use it only for that work.
> 2. I will not try to work out who anyone in it is, and I will not combine it with other data in a way that could show it. If I recognize someone by accident, I will not use that or tell anyone, and I will tell OPEN.
> 3. I will not share it with anyone, including other volunteers.
> 4. I will not put it, or any match or player from it, in a repository, issue, pull request, chat, online tool, or AI service. I may share overall results, such as an error rate.
> 5. I will keep it encrypted, on my own device.
> 6. I will delete every copy by the date OPEN gives me, at most 90 days after it was made, or sooner if OPEN asks. Then I will confirm it in writing.
> 7. If it is lost, or someone else may have seen it, I will tell OPEN the same day.
>
> Name, date, signature, copy's `export_id`
