SET LOCAL lock_timeout = '20s';
ALTER TABLE leads ADD COLUMN assigned_to_account_id UUID;
ALTER TABLE leads ADD CONSTRAINT fk_leads_assigned_to_account_id_linkedin_accounts FOREIGN KEY(assigned_to_account_id) REFERENCES linkedin_accounts (id) ON DELETE SET NULL;
CREATE INDEX ix_leads_client_assigned_to ON leads (client_id, assigned_to_account_id);
