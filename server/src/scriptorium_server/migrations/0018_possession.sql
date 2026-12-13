-- Demonstration of possession: a member uploaded a reproduction of an
-- item's publication that passed the publication check. One record per
-- member and item, read by the rule of every layer (access.py).
ALTER TABLE extraction_access RENAME TO possession;
ALTER INDEX extraction_access_pkey RENAME TO possession_pkey;
ALTER INDEX extraction_access_member RENAME TO possession_member;
