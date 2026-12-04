# Billing in ERPNext

Once a month `adspend bill` turns each client's spend in the warehouse into a draft sales invoice
in ERPNext, from the client's contract terms. An accountant checks the drafts and submits them;
the run never submits, cancels or deletes anything. [ADR 6](../adr/0006-billing-in-erpnext-as-drafts.md)
explains why.

This guide sets up the local ERPNext in Docker first, then a real one.

## Contract terms

Each client's terms are in the app, under the client in the admin's Contract section, or in the
accounts file when the app is not used:

```toml
[[clients]]
id = "kvitka"
name = "Kvitka Flowers"

[clients.billing]
fee_percent = 12.5        # the agency's fee as a share of the month's ad spend
minimum_fee_uah = 15000   # the least the fee comes to in a month with spend (default 0)
invoices_spend = true     # the agency bought the media and invoices the spend on
payment_days = 10         # days after the month's last day until payment is due (default 10)
```

A client without terms (no fee) is not billed. With `ADSPEND_APP__URL` set the terms come from
the app, the inactive clients' included, since a client still owes for the months it had spend.

## The local ERPNext

Needs Docker. The first start pulls about 2 GB and creates the site, which takes a few minutes.

```sh
make erpnext-up        # ERPNext v16 on http://localhost:8080, then its setup wizard and a key
make demo              # synthetic spend, if the warehouse has none yet
make erpnext-setup     # the fields, items, role and user billing needs
make bill              # last month's drafts; MONTH=2026-11 bills another
```

- `make erpnext-up` runs `scripts/erpnext_dev_site.py`, which completes the setup wizard for the
  company "Adspend Agency" in UAH, adds last, this and next year as fiscal years, and writes an
  administrator's API key to `data/erpnext-admin.env`, readable by you alone. Sign in to the site
  as Administrator with the password `admin` (`ERPNEXT_ADMIN_PASSWORD` sets another before the
  first start).
- `.env` needs `ADSPEND_ERPNEXT__URL=http://localhost:8080` and `ADSPEND_ERPNEXT__COMPANY="Adspend
  Agency"`, as in `.env.example`.
- `make erpnext-setup` writes the billing user's key to `data/erpnext-billing.env`, which
  `make bill` reads.
- `make erpnext-test` runs the billing tests against this ERPNext as well as the fake.
- `make erpnext-down` stops it and keeps its data in three volumes. To start over with a new
  site, delete them after it: `docker volume rm adspend-platform_erpnext-sites
  adspend-platform_erpnext-db adspend-platform_erpnext-redis-queue`.

## A real ERPNext

The site has to keep its books in UAH, and its fiscal years have to cover the months billed.

1. **An administrator's key, for the setup alone.** A user with the System Manager role opens
   their user in ERPNext (`/app/user/<their e-mail>`) and presses Generate Keys under API
   Access; ERPNext shows the secret once. Put the pair in `.env`:

   ```sh
   ADSPEND_ERPNEXT__URL=https://erp.agency.ua
   ADSPEND_ERPNEXT__COMPANY="Agency LLC"         # as ERPNext names the company
   ADSPEND_ERPNEXT__ADMIN_API_KEY=...
   ADSPEND_ERPNEXT__ADMIN_API_SECRET=...
   ```

   The address must be `https://`; keys go over plain HTTP only to `localhost`.

2. **The setup.**

   ```sh
   uv run adspend erpnext setup
   ```

   | It makes | What for |
   | --- | --- |
   | Field `Customer.adspend_client_id` | Links a customer to a client. Unique, and editable, so an accountant can link a customer entered by hand. |
   | Field `Sales Invoice.adspend_billing_key` | The client and month an invoice bills, such as `kvitka/2026-11`. Unique and read-only: one invoice per client and month. |
   | Items `ADSPEND-SPEND` and `ADSPEND-FEE` | The invoice lines: advertising spend and the agency's fee. Services, not stock. |
   | Role `Adspend Billing` | Reads and writes customers and sales invoices and creates them, reads items and accounts. No submit, cancel, delete or export. |
   | User `adspend-billing@example.com` | The user the billing run signs in as, with that role alone. `ADSPEND_ERPNEXT__BILLING_USER` names another. |

   Running it again changes nothing that is right, sets back rights or flags that drifted, and
   stops with a message when something would have to be broken to set it right: a field of the
   same name of another type, a disabled item, a role or user given more than billing needs.

3. **The billing user's key.** The first setup gives the billing user a key and writes it to
   `data/erpnext-billing.env`, readable by you alone; it is never printed. Move its two lines
   into `.env`, or into the secret the billing job reads, and take the administrator's key out
   of `.env`: nothing else needs it. `adspend erpnext setup --new-key` gives the user a new
   secret when the old one may have leaked; the old one stops working at once.

4. **A dry run, then the drafts.**

   ```sh
   uv run adspend bill --dry-run    # last month's statements, line by line; nothing is sent
   uv run adspend bill              # the drafts; --month 2026-11 bills another month
   ```

## What a run does

A month is billed once the warehouse covers three days past its end
(`ADSPEND_BILLING__SETTLE_DAYS`), because the platforms revise recent days; until then the run
stops and says when. Each client with terms and spend gets a statement: a line per platform's
spend if the spend is invoiced on, then the fee, the share of the month's spend or the minimum,
whichever is more, in hryvnias rounded half up to kopecks. The invoice is dated the month's last
day and due the contract's days after it.

The run finds the client's customer by its client id and creates one when there is none. It finds
the month's invoice by its billing key, then:

| The invoice | The run | Prints |
| --- | --- | --- |
| None yet | makes the draft | `ok   created` |
| A draft the run saved last, matching the statement | leaves it | `ok   unchanged` |
| A draft the run saved last, which the statement no longer matches | saves the statement over it, unless someone saved it in between | `ok   updated` |
| A draft someone else saved since | leaves it as they made it | `NOTE edited` |
| Submitted, with the statement's amounts | leaves it | `ok   submitted` |
| Submitted, with other amounts | leaves it, and prints both | `NOTE differs` |
| Cancelled | leaves it | `NOTE cancelled` |

A client that could not be billed prints `FAIL` with ERPNext's message, the others go on, and
the run exits with 1. Clients skipped (no terms, no spend, nothing to bill) are listed first.

## When something is off

- **A customer of the client's name exists without a client id.** The run does not take it over,
  since it may be someone else of the same name. If it is the client, fill in its Adspend client
  id in ERPNext; if not, rename one of them. Then run the month again.
- **A submitted invoice differs.** The spend changed after it was submitted, or someone changed
  the invoice. Settle the difference in ERPNext, with a credit note or an amended invoice.
- **A cancelled invoice.** The billing key stays with it, so the run makes no new one for that
  month. An amended invoice carries no billing key; make it in ERPNext as usual.
- **"Date ... is not in any active Fiscal Year".** Add the fiscal year in ERPNext.
- **HTTP 401.** The billing user's key is wrong, replaced or the user disabled: run the setup
  with `--new-key`.
- **HTTP 403.** The role lacks a right: run the setup again.
