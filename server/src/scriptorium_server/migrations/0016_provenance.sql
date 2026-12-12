-- Two provenance values, and no others: "surveillance" for an item taken
-- from a subscribed venue (formerly "venue"), "activity" for an item a
-- member's lookup, import or upload brought in (formerly also
-- "pdf_upload"). On a large collection the first update rewrites most
-- rows; it can be run beforehand in batches, and then changes nothing here.
ALTER TABLE items DROP CONSTRAINT IF EXISTS items_provenance_kind_check;
UPDATE items SET provenance_kind = 'surveillance' WHERE provenance_kind = 'venue';
UPDATE items SET provenance_kind = 'activity' WHERE provenance_kind = 'pdf_upload';
ALTER TABLE items ADD CONSTRAINT items_provenance_kind_check
    CHECK (provenance_kind IN ('surveillance', 'activity'));
