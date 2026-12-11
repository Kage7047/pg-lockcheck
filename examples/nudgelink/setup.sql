create extension if not exists pgcrypto;

CREATE TYPE public.lead_status AS ENUM (
    'new',
    'warming',
    'outreach',
    'replied',
    'converted',
    'rejected',
    'skipped'
);


CREATE FUNCTION public.update_updated_at_column() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            NEW.updated_at = NOW();
            RETURN NEW;
        END;
        $$;


create table public.clients (id uuid primary key);

create table public.linkedin_accounts (id uuid primary key);

CREATE TABLE public.leads (
    id uuid NOT NULL,
    client_id uuid NOT NULL,
    assigned_account_id uuid,
    linkedin_url character varying(512) NOT NULL,
    name character varying(255) DEFAULT ''::character varying NOT NULL,
    title character varying(255) DEFAULT ''::character varying NOT NULL,
    company character varying(255) DEFAULT ''::character varying NOT NULL,
    location character varying(255) DEFAULT ''::character varying NOT NULL,
    profile_data jsonb,
    content_brief text,
    relevance_score integer,
    relevance_reasoning text,
    status public.lead_status DEFAULT 'new'::public.lead_status NOT NULL,
    source_keywords character varying(64)[],
    purge_at timestamp with time zone,
    email character varying(255),
    email_source character varying(32),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    email_opt_out boolean DEFAULT false NOT NULL,
    campaign_id uuid,
    email_source_url character varying(1024),
    email_status character varying(16),
    email_checked_at timestamp with time zone
);


ALTER TABLE ONLY public.leads
    ADD CONSTRAINT pk_leads PRIMARY KEY (id);

ALTER TABLE ONLY public.leads
    ADD CONSTRAINT uq_leads_client_linkedin_url UNIQUE (client_id, linkedin_url);

CREATE INDEX ix_leads_client_campaign ON public.leads USING btree (client_id, campaign_id);

CREATE INDEX ix_leads_client_id ON public.leads USING btree (client_id);

CREATE INDEX ix_leads_client_status ON public.leads USING btree (client_id, status);

CREATE INDEX ix_leads_purge_at ON public.leads USING btree (purge_at);

CREATE TRIGGER trg_leads_updated_at BEFORE UPDATE ON public.leads FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();

ALTER TABLE ONLY public.leads
    ADD CONSTRAINT fk_leads_assigned_account_id_linkedin_accounts FOREIGN KEY (assigned_account_id) REFERENCES public.linkedin_accounts(id) ON DELETE SET NULL;

ALTER TABLE ONLY public.leads
    ADD CONSTRAINT fk_leads_client_id_clients FOREIGN KEY (client_id) REFERENCES public.clients(id) ON DELETE CASCADE;

-- synthetic data: 50 clients, 10 accounts, 1M leads with realistic text widths; no production data
insert into clients select gen_random_uuid() from generate_series(1,50);
insert into linkedin_accounts select gen_random_uuid() from generate_series(1,10);
create temp table c as select id, row_number() over () n from clients;
insert into leads (id, client_id, linkedin_url, name, title, company, location, profile_data, content_brief, relevance_score, status, created_at, updated_at)
select gen_random_uuid(), (select id from c where n = 1 + i % 50),
  'https://www.linkedin.com/in/person-' || i, 'Person ' || i, 'Head of Engineering', 'Company ' || (i % 20000), 'Warsaw, Poland',
  jsonb_build_object('headline', repeat('x', 200), 'about', repeat('y', 600)), repeat('brief ', 80), i % 100, 'new', now(), now()
from generate_series(1, 1000000) i;
create table lead_ids as select row_number() over () :: int n, id from leads;
alter table lead_ids add primary key (n);
analyze;
