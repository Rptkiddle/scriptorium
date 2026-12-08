-- Logins only: members are made by logging in through the login provider,
-- and API keys are no longer made or accepted. The stored key hashes are
-- removed. Rows made with a key keep their name, as the label of what they
-- uploaded and of their entries in the usage log.
ALTER TABLE members DROP COLUMN key_hash;
