# Connecting your agent to Scriptorium

Scriptorium is used through an AI agent: you ask your agent, and it searches and reads the collection for you. Nothing is installed on your machine. Your agent app connects to the server's address, and you log in once with your institution's account.

You need an agent app that supports remote MCP servers ("connectors") with a login, and two things from whoever runs the server: its address, which ends in `/mcp`, and the client ID the login knows agent apps by.

## Claude Code

```sh
claude mcp add --transport http --client-id <client ID> --callback-port 8914 scriptorium https://<server>/mcp
```

Then type `/mcp` in a session, choose `scriptorium` and authenticate. Your browser opens the login page; after you have signed in, the tools are there. The port is the one the server's administrator registered for the login's return address.

## Chat apps with connectors

In the app's connector settings, add a custom connector with the address `https://<server>/mcp`. Where the form offers a choice of OAuth client, choose your own OAuth client and enter the client ID; leave the secret empty. The app sends you to the login page the first time you use the connector.

An app of this kind keeps your login on its provider's servers and reaches Scriptorium from there.

## The notice

Before its first answer Scriptorium asks you to accept a short notice: what it receives and records. Your conversation with your agent is never sent to it; the requests your agent makes are logged. Your agent app shows the question itself, so the answer is yours and not the agent's. An app that cannot show such a question gives you a link instead: open it in your browser and accept there. You are asked once, and again when the notice changes.

## What your agent can do

| For | Tools |
|---|---|
| Finding | `lookup` (is this paper held? adds it from the registry if not), `list_items`, `search_items` (about a topic), `search_passages` (inside extractions) |
| Reading | `item`, `facets`, `bibtex`, `status` |
| Keeping | `collections`, `collection`, `collection_add`, `collection_remove`, `collection_edit`; `history_record` keeps the full, ranked result of a search |
| Exchanging files | `bibtex_import` (your .bib file in), `export` (a collection out as a .bib file or a table), `pdf_upload` and `pdf_upload_progress` |

Your collections are yours alone: no other member sees them.

### Your own library

Scriptorium works with any reference manager through `.bib` files. To bring your library in, export it as BibTeX or BibLaTeX and ask your agent to import the file: every entry with a DOI or arXiv ID is looked up and added if it is not held, and the rest are listed. To take items out, ask for a collection as a `.bib` file and import it into your reference manager.

### Donating PDFs

Ask your agent to upload a PDF or a folder of PDFs. Scriptorium gives the agent an address that accepts a set number of files for half an hour, and the agent sends them there. A PDF is used only if it matches a published work. The server's settings decide whether the PDF itself is kept once its text is stored; one that is kept is stored without highlights, notes and file metadata. Its text then becomes searchable for all members. An agent that cannot send files from where your PDFs are will say so.
