-- Who may read a full text (access.py).
--
-- A full text is open to every member when the publication carries an open
-- licence; otherwise a member reads it only after uploading a PDF of that
-- publication.

-- The licence the source records for a publication's primary location, as
-- the source names it ("cc-by"); NULL when it records none. An item without
-- a row has not been read yet and counts as closed.
CREATE TABLE item_licences (
    item     text PRIMARY KEY REFERENCES items ON DELETE CASCADE,
    licence  text,
    read_at  timestamptz NOT NULL DEFAULT now()
);

-- A member's access to the full text of an item, earned by uploading a PDF
-- of it: the PDF that was stored ("upload"), one sent when the full text
-- was held already ("repeat upload"), or the seed import ("seed").
CREATE TABLE fulltext_access (
    item        text NOT NULL REFERENCES items ON DELETE CASCADE,
    member      bigint NOT NULL REFERENCES members,
    how         text NOT NULL CHECK (how IN ('upload', 'repeat upload', 'seed')),
    granted_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (item, member)
);
CREATE INDEX fulltext_access_member ON fulltext_access (member);

-- Full texts held before this rule: the member recorded as the uploader of
-- an item's PDF has access, and so does the member whose seed import
-- brought a full text whose PDF has not arrived.
INSERT INTO fulltext_access (item, member, how, granted_at)
SELECT item, uploaded_by, 'upload', min(uploaded_at) FROM files
WHERE uploaded_by IS NOT NULL GROUP BY item, uploaded_by;

INSERT INTO fulltext_access (item, member, how)
SELECT i.key, i.provenance_member, 'seed' FROM items i
WHERE i.has_fulltext AND i.provenance_member IS NOT NULL AND i.provenance_kind = 'pdf_upload'
  AND NOT EXISTS (SELECT 1 FROM files f WHERE f.item = i.key)
ON CONFLICT DO NOTHING;
