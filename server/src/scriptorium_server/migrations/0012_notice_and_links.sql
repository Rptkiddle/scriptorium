-- The notice a member accepts before the server answers them, kept by the
-- server: who accepted which notice text, when, and how (in the agent
-- app's dialog, or on the page a personal link opens). A changed text has
-- a new id, so every member is asked again.
CREATE TABLE notice_acceptances (
    member       bigint NOT NULL REFERENCES members ON DELETE CASCADE,
    notice       text NOT NULL,             -- the id of the text accepted
    how          text NOT NULL,             -- dialog | link
    accepted_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (member, notice)
);

-- Short-lived links that work once and act for one member: the page on
-- which a member accepts the notice, an address a PDF is sent to, a file
-- of results to fetch. Only the hash of a link's secret part is kept.
CREATE TABLE links (
    token_hash  text PRIMARY KEY,
    kind        text NOT NULL,              -- notice | upload | export
    member      bigint NOT NULL REFERENCES members ON DELETE CASCADE,
    payload     jsonb NOT NULL DEFAULT '{}',
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    uses_left   integer NOT NULL DEFAULT 1
);
CREATE INDEX links_expiry ON links (expires_at);
