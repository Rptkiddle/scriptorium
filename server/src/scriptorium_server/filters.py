"""The filters of the find tools, as one described schema.

The API and the MCP tools share this model, so an agent reads each
filter's meaning in the tool's input schema. retrieval.where() turns a
filters object into the condition on items.
"""

from pydantic import BaseModel, ConfigDict, Field


class Filters(BaseModel):
    """Filters narrow a request to the items the user means. Several values
    in one filter match any of them. Different filters must all match.
    Example: {"types": ["journalArticle", "conferencePaper"], "year_from": 2024}"""

    model_config = ConfigDict(extra="forbid")

    authors: list[str] | None = Field(
        None, description="Items by any of these authors. Matching is by surname only, so"
                          " authors who share a surname are not told apart: check the returned"
                          " author names.")
    authors_all: list[str] | None = Field(
        None, description="Items by all of these authors together (co-authored items)."
                          " Matching is by surname only.")
    years: list[int] | None = Field(None, description="Items published in any of these years.")
    year_from: int | None = Field(None, description="Items published in this year or later.")
    year_to: int | None = Field(None, description="Items published in this year or earlier.")
    venues: list[str] | None = Field(
        None, description="Items from any of these venues (journals, proceedings, preprint"
                          " servers). The name must match exactly: find it with facets"
                          " (field venue) first.")
    publishers: list[str] | None = Field(
        None, description="Items from any of these publishers. The name must match exactly:"
                          " find it with facets (field publisher) first.")
    types: list[str] | None = Field(
        None, description="Items of any of these types. The primary types are journalArticle"
                          " (a peer-reviewed article published in a journal), conferencePaper"
                          " (a peer-reviewed publication in conference proceedings) and preprint"
                          " (a manuscript posted on a preprint server; it has not been peer"
                          " reviewed). There are also several other kinds of publication: facets"
                          " (field type) lists the types this collection holds.")
    has_extractions: bool | None = Field(
        None, description="true: only items whose extractions (paragraphs of full text) this"
                          " user may read. false: only items without them.")
    added_since: str | None = Field(
        None, description="Items added to the collection on or after this date (YYYY-MM-DD).")
    provenance: list[str] | None = Field(
        None, description="How an item entered the collection: surveillance (added by"
                          " Scriptorium) or user_activity (contributed by user of Scriptorium).")
    collections: list[str] | None = Field(
        None, description="Only items in any of these collections of the user (by number or"
                          " name).")
    item_keys: list[str] | None = Field(
        None, description="Only these items, by item key. Use it to search the paragraphs of"
                          " particular items with search_passages.")
    text: str | None = Field(
        None, description='Words the item must contain, matched as whole words in any case.'
                          ' You can use "a phrase" in quotes, or between alternatives, and'
                          ' -word to exclude.')
    text_in: str | None = Field(
        None, description="Where the words of text are looked for: all (title, abstract,"
                          " authors and venue; the default), title, abstract, authors or venue.")
