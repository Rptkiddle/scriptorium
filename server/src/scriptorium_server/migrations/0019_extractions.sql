-- Where each item's extractions came from, and which version of the work
-- they were made from; a section heading on passages; and what the server
-- remembers about the outside hosts it asks.

-- One row per item that has extractions. `version` is in OpenAlex's terms;
-- NULL when the source does not say (a member's upload).
CREATE TABLE extractions (
    item          text PRIMARY KEY REFERENCES items ON DELETE CASCADE,
    source        text NOT NULL,              -- upload | pmc | s2orc | ...
    source_id     text NOT NULL DEFAULT '',   -- the source's own identifier of the copy
    format        text NOT NULL,              -- tei | jats | s2orc
    version       text CHECK (version IN ('submittedVersion', 'acceptedVersion', 'publishedVersion')),
    copy_licence  text NOT NULL DEFAULT '',   -- the licence the source states for this copy
    obtained_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX extractions_source ON extractions (source, source_id);

INSERT INTO extractions (item, source, format)
SELECT key, 'upload', 'tei' FROM items WHERE has_extractions;

-- The heading of the section a passage stands in; '' when unknown.
ALTER TABLE passages ADD COLUMN section text NOT NULL DEFAULT '';

-- A text looked for at a source and not obtained, so that it is not looked
-- for again every week.
CREATE TABLE acquisition_misses (
    item     text NOT NULL REFERENCES items ON DELETE CASCADE,
    source   text NOT NULL,
    reason   text NOT NULL,
    at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (item, source)
);

-- An outside host that refused the server and is left alone until a time.
CREATE TABLE host_stops (
    host     text PRIMARY KEY,
    until    timestamptz NOT NULL,
    reason   text NOT NULL,
    since    timestamptz NOT NULL DEFAULT now()
);

-- Requests sent to each outside host, per day.
CREATE TABLE host_usage (
    host      text NOT NULL,
    day       date NOT NULL,
    requests  bigint NOT NULL DEFAULT 0,
    refused   bigint NOT NULL DEFAULT 0,   -- answered 429
    PRIMARY KEY (host, day)
);
