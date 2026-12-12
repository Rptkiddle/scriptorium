-- The three layers of an item: metadata, extractions (what is extracted
-- from a publication's text: passages and their vectors) and
-- reproductions (copies of the publication itself, such as its PDF).
-- Tables, columns and job kinds take these names. Nothing is rewritten.

ALTER TABLE items RENAME COLUMN has_fulltext TO has_extractions;

ALTER TABLE fulltext_access RENAME TO extraction_access;
ALTER INDEX fulltext_access_pkey RENAME TO extraction_access_pkey;
ALTER INDEX fulltext_access_member RENAME TO extraction_access_member;

ALTER TABLE files RENAME TO reproductions;
ALTER INDEX files_pkey RENAME TO reproductions_pkey;
ALTER INDEX files_item RENAME TO reproductions_item;

-- The MD5 of each reproduction that extractions were made from and that
-- is not held, so the same file is recognised when it is sent again.
ALTER TABLE pending_files RENAME TO reproduction_fingerprints;
ALTER INDEX pending_files_pkey RENAME TO reproduction_fingerprints_pkey;

UPDATE jobs SET kind = 'extraction' WHERE kind = 'fulltext';
