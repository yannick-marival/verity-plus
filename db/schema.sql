-- VERITY+ — schéma de données (docs/plan.md, « Schéma de données »).
-- Dix-neuf tables et deux vues. Écart au plan, approuvé en phase 1 :
--   captures.kind accepte 'texte' (texte extrait des octets capturés).
-- gen_random_uuid() (Postgres 13+) et sha256() (Postgres 11+) sont natifs.

create table investigations (
  id uuid primary key default gen_random_uuid(),
  question text not null,
  level smallint not null check (level between 1 and 3),
  mode text not null check (mode in ('public', 'confidentiel')),
  status text not null default 'en_cours' check (status in ('en_cours', 'terminee', 'echec')),
  subject_is_person boolean not null default false,
  purpose text,                              -- finalité
  legal_basis text check (legal_basis in
    ('consentement', 'contrat', 'interet_preponderant', 'obligation_legale')),
  client text,                               -- mandant
  data_categories text[],
  retention_until date not null default (current_date + 365), -- date de purge
  data_key_wrapped bytea,                    -- clé de l'enquête, chiffrée ; la détruire = effacement
  created_at timestamptz not null default now(),
  finished_at timestamptz,
  check (not subject_is_person or (mode = 'confidentiel' and purpose is not null
    and legal_basis is not null and client is not null and data_categories is not null))
);

create table sources (
  id bigserial primary key,
  investigation_id uuid not null references investigations(id) on delete cascade,
  url text not null,
  final_url text,
  redirect_chain text[],
  canonical_url text,
  domain text not null,
  publisher text,
  owner_group text,                          -- groupe d'éditeurs, config/sources.yaml
  author text,
  source_type text not null check (source_type in
    ('registre', 'officiel', 'judiciaire', 'academique', 'presse', 'verification',
     'blog', 'forum', 'autre')),
  tier char(1) not null default 'E' check (tier in ('A', 'B', 'C', 'D', 'E')),
  is_primary boolean generated always as (tier in ('A', 'B')) stored,
  published_at date,
  modified_at date,
  first_archived_at date,                    -- première capture Wayback connue
  domain_created_at date,                    -- RDAP
  tranco_rank int,
  retrieved_at timestamptz not null default now(),
  http_status smallint,
  http_headers jsonb,
  server_ip inet,
  sha256 char(64) not null,
  simhash bigint not null,                   -- 64 bits stockés signés
  cluster_id bigint references sources(id),  -- groupe de quasi-doublons
  origin_id bigint references sources(id),   -- origine commune (dépêche reprise, source citée)
  flags text[] not null default '{}',        -- diffusion_coordonnee, date_douteuse, imitation…
  archive_url text,
  r2_key text not null,
  injection_flag boolean not null default false,
  last_checked_at timestamptz,
  retracted boolean not null default false,  -- page disparue ou retirée
  unique (investigation_id, sha256)
);

create table passages (
  id bigserial primary key,                  -- affiché P-000123
  source_id bigint not null references sources(id) on delete cascade,
  ordinal int not null,
  text text not null,
  char_start int not null,
  char_end int not null,
  lang text,
  unique (source_id, ordinal)
);

create table agent_runs (
  id bigserial primary key,
  investigation_id uuid not null references investigations(id) on delete cascade,
  agent text not null check (agent in
    ('researcher', 'analyst', 'independent', 'adversarial', 'auditor', 'synthesizer')),
  provider text not null,
  model text not null,
  prompt_version text not null,
  prompt_sha256 char(64),
  input_passages bigint[],                   -- extraits fournis
  output jsonb,                              -- réponse validée, pour rejouer
  input_tokens int,
  output_tokens int,
  cost_usd numeric(10, 6),
  refusal_kind text not null default 'aucun' check (refusal_kind in
    ('aucun', 'partiel', 'evasif', 'hors_sujet', 'refus')),
  canary_leak boolean not null default false,
  rerun_of bigint references agent_runs(id), -- reprise d'un refus
  started_at timestamptz not null default now(),
  ended_at timestamptz
);

create table claims (
  id bigserial primary key,
  investigation_id uuid not null references investigations(id) on delete cascade,
  run_id bigint not null references agent_runs(id),
  text text not null,
  claim_type text not null check (claim_type in
    ('fait', 'inference', 'hypothese', 'accusation', 'declaration', 'opinion',
     'interpretation')),
  critical boolean not null default false,   -- second vérificateur obligatoire
  time_scope text not null default 'ponctuel' check (time_scope in
    ('ponctuel', 'etat_actuel', 'historique')),
  freshness_class text,                      -- clé de config/fraicheur.yaml
  attributed_to text,                        -- « selon X », « X déclare »
  subject text,
  premises bigint[],                         -- pour une inférence
  created_at timestamptz not null default now(),
  check (claim_type not in ('accusation', 'declaration') or attributed_to is not null)
);

create table claim_evidence (
  claim_id bigint not null references claims(id) on delete cascade,
  passage_id bigint not null references passages(id),
  relation text check (relation in ('soutient', 'soutient_en_partie', 'contredit', 'neutre')),
  checks_passed boolean,                     -- chiffres, noms, dates
  interested_source boolean not null default false, -- la source parle de son auteur
  wording_trap boolean not null default false,      -- négation, conditionnel, citation rapportée
  judge_run_id bigint references agent_runs(id),
  judge_rationale text,
  judge2_run_id bigint references agent_runs(id),  -- second vérificateur
  judge2_relation text check (judge2_relation in
    ('soutient', 'soutient_en_partie', 'contredit', 'neutre')),
  primary key (claim_id, passage_id)
);

create table verdicts (
  claim_id bigint primary key references claims(id) on delete cascade,
  status text not null check (status in
    ('confirmee', 'partiellement_confirmee', 'contestee', 'non_verifiee', 'refutee')),
  rule text not null,                        -- règle appliquée, dont 'perimee'
  independent_supports int not null,         -- origines différentes
  contradictions int not null,
  as_of date not null default current_date,  -- « état au »
  freshest_evidence date,
  expires_at date,                           -- revérification due
  decided_at timestamptz not null default now()
);

create table refusals (
  id bigserial primary key,
  run_id bigint not null references agent_runs(id) on delete cascade,
  excerpt text not null,
  kind text not null check (kind in ('partiel', 'evasif', 'hors_sujet', 'refus')),
  policy_decision text not null check (policy_decision in ('dans_politique', 'hors_politique')),
  rerun_id bigint references agent_runs(id),
  created_at timestamptz not null default now()
);

create table search_queries (
  id bigserial primary key,
  investigation_id uuid not null references investigations(id) on delete cascade,
  subquestion text not null,
  engine text not null check (engine in
    ('tavily', 'exa', 'openalex', 'zefix', 'wayback', 'factcheck', 'autre')),
  query text not null,
  lang text,
  filters jsonb,
  round smallint not null default 1,
  results int,
  new_groups int,                            -- arrêt par saturation
  ran_at timestamptz not null default now()
);

create table search_hits (
  query_id bigint not null references search_queries(id) on delete cascade,
  source_id bigint not null references sources(id) on delete cascade,
  rank smallint,
  primary key (query_id, source_id)          -- base de l'estimation de Chapman
);

create table coverage (
  investigation_id uuid not null references investigations(id) on delete cascade,
  subquestion text not null,
  source_family text not null check (source_family in
    ('registres', 'officiel', 'presse', 'academique', 'archives', 'verifications')),
  state text not null check (state in ('cherche', 'trouve', 'rien_trouve', 'inaccessible')),
  note text,                                 -- paywall, 403, blocage…
  primary key (investigation_id, subquestion, source_family)
);

create table captures (
  id bigserial primary key,
  source_id bigint not null references sources(id) on delete cascade,
  kind text not null check (kind in ('brut', 'texte', 'ecran', 'pdf', 'wayback')),
  location text not null,                    -- clé R2 ou URL Wayback
  sha256 char(64),
  bytes int,
  tool text not null,                        -- outil et version
  captured_at timestamptz not null default now()
);

create table timestamps (
  id bigserial primary key,
  investigation_id uuid references investigations(id) on delete cascade, -- vide : tête du journal
  subject text not null check (subject in ('manifeste', 'tete_journal')),
  digest char(128) not null,                 -- SHA-512 horodaté
  authority text not null check (authority in ('freetsa', 'opentimestamps', 'qualifie')),
  token_r2_key text not null,                -- fichier .tsr ou .ots
  state text not null default 'en_attente' check (state in ('en_attente', 'confirme', 'echec')),
  requested_at timestamptz not null default now(),
  confirmed_at timestamptz
);

create table audit_log (
  seq bigint primary key,                    -- attribué sous verrou : ordre de la chaîne
  at timestamptz not null default now(),
  actor text not null,                       -- e-mail Access, agent ou tâche
  action text not null,
  investigation_id uuid,                     -- sans clé étrangère : survit à la purge
  object_type text,
  object_id text,
  detail jsonb not null default '{}',        -- identifiants et empreintes, jamais de contenu
  prev_hash char(64),
  hash char(64) not null unique
);

create function audit_chain() returns trigger language plpgsql as $$
begin
  perform pg_advisory_xact_lock(4242);
  select seq + 1, hash into new.seq, new.prev_hash from audit_log order by seq desc limit 1;
  new.seq := coalesce(new.seq, 1);
  new.hash := encode(sha256(convert_to(concat_ws('|',
    coalesce(new.prev_hash, ''), new.seq::text,
    to_char(new.at at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
    new.actor, new.action, coalesce(new.investigation_id::text, ''),
    coalesce(new.object_type, ''), coalesce(new.object_id, ''), new.detail::text), 'UTF8')), 'hex');
  return new;
end $$;

create function audit_append_only() returns trigger language plpgsql as $$
begin
  raise exception 'audit_log est en ajout seul';
end $$;

create trigger audit_chain before insert on audit_log
  for each row execute function audit_chain();
create trigger audit_no_change before update or delete on audit_log
  for each row execute function audit_append_only();
create trigger audit_no_truncate before truncate on audit_log
  for each statement execute function audit_append_only();

create table human_checks (
  id bigserial primary key,
  claim_id bigint not null references claims(id) on delete cascade,
  passage_id bigint not null references passages(id),
  judge_relation text not null,              -- avis du juge, masqué pendant ton contrôle
  human_relation text not null check (human_relation in
    ('soutient', 'soutient_en_partie', 'contredit', 'neutre')),
  checked_at timestamptz not null default now()
);

create table quota_usage (
  provider text not null,
  day date not null default current_date,
  used numeric not null,
  quota numeric,                             -- alerte à 80 %
  primary key (provider, day)
);

create table data_requests (
  id bigserial primary key,
  kind text not null check (kind in ('acces', 'rectification', 'effacement', 'opposition')),
  subject_name text not null,
  received_at date not null default current_date,
  due_at date not null default (current_date + 30),
  answered_at date,
  note text
);

create table bench_cases (
  id text primary key,                       -- B-001
  category text not null check (category in
    ('factuel', 'contradiction', 'non_verifiable', 'controverse', 'desinformation', 'fraicheur')),
  question text not null,
  expected jsonb not null                    -- affirmations, statuts, sources et preuves clés
);

create table bench_results (
  id bigserial primary key,
  case_id text not null references bench_cases(id),
  investigation_id uuid references investigations(id) on delete set null,
  phase smallint not null,
  scores jsonb not null,                     -- 7 dimensions, liberté, rappel, pièges, fraîcheur
  ran_at timestamptz not null default now()
);

create view registre_traitements as
select i.purpose as finalite,
       i.legal_basis as motif,
       array_agg(distinct c) filter (where c is not null) as categories_donnees,
       count(distinct i.id) as enquetes,
       max(i.retention_until) as purge_au_plus_tard
from investigations i
left join lateral unnest(i.data_categories) as c on true
where i.subject_is_person
group by i.purpose, i.legal_basis;

create view depenses_mois as
select date_trunc('month', started_at) as mois, sum(cost_usd) as total_usd
from agent_runs
group by 1;                                  -- plafond mensuel : 16 $ puis 20 $

create index on sources (investigation_id);
create index on sources (cluster_id);
create index on sources (origin_id);
create index on passages (source_id);
create index on claims (investigation_id);
create index on captures (source_id);
create index on search_hits (source_id);
create index on verdicts (expires_at);
create index on investigations (retention_until);
create index on human_checks (claim_id);

-- Rôles (à créer une fois, phase 8) : verity_app sans DELETE, verity_purge seul à effacer.
-- grant select, insert, update on all tables in schema public to verity_app;
-- grant select, delete on investigations, data_requests to verity_purge;
