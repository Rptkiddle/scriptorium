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
        None, description="Items by any of these authors. Give a surname, or a surname with a"
                          " given name or initial (\"Jane Smith\", \"Smith, J.\"). A surname"
                          " alone matches every author with that surname. With a given name,"
                          " the first letter must agree, and two full first names must be"
                          " equal. Authors with the same full name are not told apart.")
    authors_all: list[str] | None = Field(
        None, description="Items by all of these authors together (co-authored items)."
                          " Names match as in authors.")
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
                          " (an article published in a journal, usually peer reviewed),"
                          " conferencePaper (a publication in conference proceedings, usually"
                          " peer reviewed) and preprint (a manuscript posted on a preprint"
                          " server; it has not been peer reviewed). Scriptorium may hold other"
                          " types; facets (field type) lists the types it holds.")
    has_extractions: bool | None = Field(
        None, description="true: only items whose extractions (paragraphs of full text) this"
                          " user may read. false: only items without extractions this user may"
                          " read, whether Scriptorium holds none or they are closed to this"
                          " user; item shows which.")
    added_since: str | None = Field(
        None, description="Items added to Scriptorium on or after this date (YYYY-MM-DD).")
    provenance: list[str] | None = Field(
        None, description="How an item entered Scriptorium: surveillance (added by"
                          " Scriptorium) or user_activity (contributed by a user of Scriptorium).")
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
