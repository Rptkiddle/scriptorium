-- A venue too broad to take whole can name the subjects it is cut to: the
-- IDs of OpenAlex fields ("33" Social Sciences) and subfields ("1702"
-- Artificial Intelligence). A work is then admitted only when the field or
-- the subfield of its primary topic is listed. Empty: no subject rule.
ALTER TABLE venues ADD COLUMN subjects text[] NOT NULL DEFAULT '{}';
