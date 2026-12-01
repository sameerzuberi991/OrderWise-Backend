-- OrderWise demo schema. Run once in the Supabase SQL editor (or psql).
-- Row level security is on with no policies: only the server can reach these tables.

create table if not exists retailers (
  id         bigint generated always as identity primary key,
  name       text not null,
  phone      text not null unique,
  area       text not null
);

create table if not exists products (
  id          bigint generated always as identity primary key,
  name        text not null,
  sku         text not null unique,
  unit_price  numeric(10,2) not null,   -- PKR
  stock_level integer not null default 0,
  expiry_flag boolean not null default false,  -- "expiring soon" badge (derived from expiry_date)
  expiry_date date,                            -- due/best-before date; null = not tracked
  active      boolean not null default true    -- soft-delete: false = pulled from the shelf
);

-- Additive columns for databases created before inventory management existed.
alter table products add column if not exists expiry_date date;
alter table products add column if not exists active boolean not null default true;

create table if not exists orders (
  id          bigint generated always as identity primary key,
  retailer_id bigint not null references retailers(id),
  status      text not null default 'pending' check (status in ('pending', 'fulfilled')),
  created_at  timestamptz not null default now()
);

create table if not exists order_items (
  id         bigint generated always as identity primary key,
  order_id   bigint not null references orders(id) on delete cascade,
  product_id bigint not null references products(id),
  quantity   integer not null check (quantity > 0)
);

create index if not exists idx_orders_created_at on orders (created_at desc);
create index if not exists idx_order_items_order on order_items (order_id);
create index if not exists idx_products_active on products (active);

-- =====================================================================
-- Shared foundation (FastAPI backend). Everything below is additive and
-- safe to re-run; the Node prototype keeps working against the same DB.
-- Mirrors app/models.py: change both together.
-- =====================================================================

-- pgvector: fuzzy product-name matching (WhatsApp NLU and invoice matching).
-- Kept in Supabase's `extensions` schema, out of the public web API.
create schema if not exists extensions;
create extension if not exists vector with schema extensions;

-- ---- additions to the prototype's tables -----------------------------
alter table retailers   add column if not exists segment text;             -- e.g. gold / regular; used by offers
alter table products    add column if not exists category text;
alter table products    add column if not exists price_floor numeric(10,2); -- never sell below this
alter table order_items add column if not exists unit_price numeric(10,2);  -- price charged at order time

do $$ begin
  alter table products add constraint products_floor_not_above_price
    check (price_floor is null or price_floor <= unit_price);
exception when duplicate_object then null; end $$;

-- Other names a retailer might type for a product (Roman Urdu, shorthand).
create table if not exists product_aliases (
  id         bigint generated always as identity primary key,
  product_id bigint not null references products(id) on delete cascade,
  alias      text not null
);
-- The alias's meaning as a vector, for matching what retailers type (decision G10).
-- 384 = intfloat/multilingual-e5-small. Filled by refresh_aliases, not by hand.
alter table product_aliases add column if not exists embedding extensions.vector(384);

-- ---- login and roles -------------------------------------------------
-- retailers.phone is the identity: the WhatsApp number and the web login match on it.
create table if not exists users (
  id          bigint generated always as identity primary key,
  phone       text not null unique,          -- digits with country code, e.g. 923001234567
  name        text not null,
  role        text not null check (role in ('retailer', 'distributor')),
  retailer_id bigint references retailers(id) on delete cascade,
  pin_hash    text not null,
  active      boolean not null default true,
  created_at  timestamptz not null default now(),
  check (role <> 'retailer' or retailer_id is not null)
);

-- ---- engine (Faizan) -------------------------------------------------
create table if not exists offers (
  id               bigint generated always as identity primary key,
  name             text not null,
  product_id       bigint references products(id) on delete cascade,  -- null = use category (or everything)
  category         text,
  discount_type    text not null check (discount_type in ('percent', 'flat')),
  discount_value   numeric(10,2) not null check (discount_value > 0),
  min_qty          integer not null default 1 check (min_qty > 0),
  retailer_segment text,                                              -- null = every retailer
  starts_at        timestamptz not null default now(),
  ends_at          timestamptz,                                       -- null = no end date
  stackable        boolean not null default false,
  active           boolean not null default true
);

-- One row per decision. The engine and reconciliation both write here.
create table if not exists decision_traces (
  id             uuid primary key default gen_random_uuid(),
  created_at     timestamptz not null default now(),
  kind           text not null check (kind in ('engine', 'reconciliation')),
  action         text not null,
  retailer_id    bigint references retailers(id) on delete set null,
  inputs         jsonb not null default '{}',
  rules_fired    jsonb not null default '[]',
  outcome        jsonb not null default '{}',
  explanation    text not null default '',
  model          text,
  prompt_version text,
  latency_ms     integer
);

-- ---- khata and reconciliation (Sameer) --------------------------------
-- Ledger lines; the balance is never stored, always derived (see the view).
create table if not exists khata_entries (
  id          bigint generated always as identity primary key,
  retailer_id bigint not null references retailers(id) on delete cascade,
  entry_type  text not null check (entry_type in ('debit', 'credit', 'adjustment')),
  amount      numeric(12,2) not null,   -- positive for debit/credit; signed for adjustment
  order_id    bigint references orders(id) on delete set null,
  note        text,
  created_at  timestamptz not null default now(),
  check (amount <> 0 and (entry_type = 'adjustment' or amount > 0))
);

-- Positive balance = the retailer owes the distributor.
create or replace view khata_balances as
select r.id as retailer_id,
       coalesce(sum(case k.entry_type when 'credit' then -k.amount else k.amount end), 0)::numeric(12,2) as balance
from retailers r
left join khata_entries k on k.retailer_id = r.id
group by r.id;

create table if not exists invoices (
  id             bigint generated always as identity primary key,
  retailer_id    bigint not null references retailers(id) on delete cascade,
  source         text not null check (source in ('ocr', 'manual')),
  status         text not null default 'uploaded'
                 check (status in ('uploaded', 'processing', 'extracted', 'reconciled', 'failed')),
  file_path      text,
  invoice_number text,
  invoice_date   date,
  total          numeric(12,2),
  raw_text       text,
  created_at     timestamptz not null default now()
);

-- Added for reconciliation v1: the order an invoice was matched to, and why
-- reading a photo failed (shown to the retailer).
alter table invoices add column if not exists order_id bigint references orders(id) on delete set null;
alter table invoices add column if not exists error text;

-- Architecture map G8: where an order came from, and the decision that priced it.
alter table orders add column if not exists source text not null default 'whatsapp';
alter table orders add column if not exists trace_id uuid references decision_traces(id) on delete set null;
do $$ begin
  alter table orders add constraint orders_source_check check (source in ('whatsapp', 'web'));
exception when duplicate_object then null; end $$;

create table if not exists invoice_lines (
  id          bigint generated always as identity primary key,
  invoice_id  bigint not null references invoices(id) on delete cascade,
  line_no     integer not null,
  description text not null,
  product_id  bigint references products(id) on delete set null,
  quantity    numeric(10,2) not null,
  unit_price  numeric(10,2),
  line_total  numeric(12,2)
);

create table if not exists reconciliation_results (
  id              bigint generated always as identity primary key,
  invoice_id      bigint not null references invoices(id) on delete cascade,
  invoice_line_id bigint references invoice_lines(id) on delete cascade,
  order_id        bigint references orders(id) on delete set null,
  result          text not null check (result in ('matched', 'qty_mismatch', 'price_mismatch',
                  'missing_in_order', 'missing_in_invoice', 'total_mismatch')),
  expected        jsonb not null default '{}',
  actual          jsonb not null default '{}',
  explanation     text not null default '',
  trace_id        uuid references decision_traces(id) on delete set null,
  created_at      timestamptz not null default now()
);

create index if not exists idx_orders_retailer on orders (retailer_id, created_at desc);
create index if not exists idx_khata_retailer on khata_entries (retailer_id, created_at desc);
create index if not exists idx_traces_created on decision_traces (created_at desc);
create index if not exists idx_traces_retailer on decision_traces (retailer_id);
create index if not exists idx_invoices_retailer on invoices (retailer_id, created_at desc);
create index if not exists idx_product_aliases_product on product_aliases (product_id);

-- ---- decisions of 29 Nov 2026 (architecture map G3, G4, G9) -------------
-- G3: pieces per carton/peti; NULL = not sold by the carton. Units become pieces before the engine.
alter table products add column if not exists pack_size integer;
do $$ begin
  alter table products add constraint products_pack_size_positive check (pack_size is null or pack_size > 0);
exception when duplicate_object then null; end $$;
-- G9: no proactive WhatsApp message before the retailer opted in.
alter table retailers add column if not exists whatsapp_opt_in_at timestamptz;
-- G4: one reminder per retailer, product and predicted due date, so nobody is messaged twice.
create table if not exists reminders (
  id          bigint generated always as identity primary key,
  retailer_id bigint not null references retailers(id) on delete cascade,
  product_id  bigint not null references products(id) on delete cascade,
  due_on      date not null,
  remind_on   date not null,
  status      text not null default 'scheduled' check (status in ('scheduled', 'sent', 'failed', 'ordered')),
  message_id  text,
  sent_at     timestamptz,
  trace_id    uuid references decision_traces(id) on delete set null,
  created_at  timestamptz not null default now(),
  unique (retailer_id, product_id, due_on)
);
create index if not exists idx_reminders_remind_on on reminders (remind_on, status);

-- ---- in-app messaging (Unaiza, 1 Dec 2026) -----------------------------
-- The retailer's chat with the ordering agent, both directions. Replaces the
-- WhatsApp channel: the identity is the app login (users.id), not a phone number.
create table if not exists messages (
  id          bigint generated always as identity primary key,
  user_id     bigint not null references users(id) on delete cascade,
  retailer_id bigint references retailers(id) on delete cascade,
  direction   text not null check (direction in ('in', 'out')),  -- in = from the retailer
  body        text not null,
  client_id   text,                          -- the app's id for a message it sent; a retry is stored once
  created_at  timestamptz not null default now(),
  unique (user_id, client_id)
);
create index if not exists idx_messages_user on messages (user_id, id desc);

-- ---- lock the tables to the server -------------------------------------
-- Supabase exposes the public schema through its web API. Row level security
-- with no policies means only the server (service key, or the direct Postgres
-- connection) can read or write; the public anon key gets nothing.
alter table retailers              enable row level security;
alter table products               enable row level security;
alter table orders                 enable row level security;
alter table order_items            enable row level security;
alter table product_aliases        enable row level security;
alter table users                  enable row level security;
alter table offers                 enable row level security;
alter table decision_traces        enable row level security;
alter table khata_entries          enable row level security;
alter table invoices               enable row level security;
alter table invoice_lines          enable row level security;
alter table reconciliation_results enable row level security;
alter table reminders              enable row level security;
alter table messages               enable row level security;
-- Make the view obey the caller's permissions, not its owner's.
alter view khata_balances set (security_invoker = true);
