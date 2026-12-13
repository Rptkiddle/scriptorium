-- The provenance of an item a member's lookup, import or upload brought in
-- is named "user_activity" (formerly "activity").
ALTER TABLE items DROP CONSTRAINT IF EXISTS items_provenance_kind_check;
UPDATE items SET provenance_kind = 'user_activity' WHERE provenance_kind = 'activity';
ALTER TABLE items ADD CONSTRAINT items_provenance_kind_check
    CHECK (provenance_kind IN ('surveillance', 'user_activity'));
