"""Command line: add documents, review them, ask questions, export, serve, MCP."""

import argparse
import sys
from datetime import date
from pathlib import Path

from docdesk.ask import Answer, Totals, ask, totals
from docdesk.export import export_documents, export_items
from docdesk.reader import IMAGE_TYPES, MAX_BYTES, TEXT_TYPES, DocumentError
from docdesk.store import CorrectionError, Doc, Store, default_data_dir

PORT = 4409


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docdesk", description="Document AI for a small office.")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir(), help="where the documents are kept")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("add", help="read files, or every PDF and text file in a folder").add_argument("paths", nargs="+", type=Path)
    commands.add_parser("list", help="show every document with its status")
    commands.add_parser("review", help="show the documents that need a person, and why")
    commands.add_parser("show", help="show one document's fields, confidence and place").add_argument("id", type=int)
    approve = commands.add_parser("approve", help="mark a document as checked")
    approve.add_argument("id", type=int)
    correct = commands.add_parser("correct", help="fix fields, for example: correct 3 total=120.50 issue_date=2026-03-14")
    correct.add_argument("id", type=int)
    correct.add_argument("changes", nargs="+", metavar="field=value")
    commands.add_parser("remove", help="forget a document").add_argument("id", type=int)
    question = commands.add_parser("ask", help="ask a question about the documents")
    question.add_argument("question", nargs="+")
    money = commands.add_parser("totals", help="exact sum of checked documents")
    money.add_argument("--supplier")
    money.add_argument("--from", dest="start", type=date.fromisoformat, metavar="YYYY-MM-DD")
    money.add_argument("--to", dest="end", type=date.fromisoformat, metavar="YYYY-MM-DD")
    money.add_argument("--type", action="append", choices=("invoice", "receipt", "bill"))
    export = commands.add_parser("export", help="write a CSV that is safe to open in a spreadsheet")
    export.add_argument("file", type=Path)
    export.add_argument("--items", action="store_true", help="one row per line item instead of per document")
    serve = commands.add_parser("serve", help="open the web page on this computer only")
    serve.add_argument("--port", type=int, default=PORT)
    commands.add_parser("mcp", help="serve the documents to an MCP client over stdio (read-only)")
    return parser


def _line(doc: Doc) -> str:
    ex = doc.extraction
    total = f"{ex.value('currency') or ''} {ex.value('total')}" if ex.value("total") else ""
    return (f"{doc.id:>3}  {doc.status:<12} {ex.doc_type.value:<8} {(ex.value('supplier') or '?')[:30]:<30} "
            f"{(ex.value('number') or '')[:14]:<14} {ex.value('issue_date') or '':<10} {total.strip():>14}  {doc.name}")


def _show(doc: Doc) -> None:
    ex = doc.extraction
    print(f"{doc.name}  [{doc.status}]")
    print(f"  type: {ex.doc_type.value} (confidence {ex.doc_type.confidence:.2f})")
    for name, f in ex.fields.items():
        where = f"page {f.place.page}, line {f.place.line}, characters {f.place.start}-{f.place.end}" if f.place else "no place"
        print(f"  {name:<11} {f.value:<30} confidence {f.confidence:.2f}  {where}  [{f.source}]")
    for i in ex.items:
        where = f"page {i.place.page}, line {i.place.line}" if i.place else ""
        print(f"  item        {i.description[:40]:<40} {i.amount:>10}  confidence {i.confidence:.2f}  {where}")
    for problem in ex.problems:
        print(f"  NEEDS REVIEW: {problem}")
    for note in ex.notes:
        print(f"  note: {note}")


def _print_totals(result: Totals) -> None:
    print(result.text())
    for c in result.counted:
        print(f"  {c.issued}  {c.doc_type:<8} {c.currency} {c.total:>10,.2f}  {c.name}")


def _print_answer(answer: Answer) -> None:
    if answer.totals:
        _print_totals(answer.totals)
    elif answer.kind == "passages":
        for hit in answer.hits:
            quote = " ".join(s for i, s in enumerate(hit.passage.sentences) if i in hit.highlight)
            print(f"{hit.passage.name}, page {hit.passage.page}: {quote}")
    else:
        print(answer.text)


def _add(store: Store, paths: list[Path]) -> int:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files += sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in (*TEXT_TYPES, *IMAGE_TYPES))
        else:
            files.append(path)
    failed = 0
    for path in files:
        try:
            if not path.is_file():
                raise DocumentError(f"{path.name}: no such file.")
            if path.stat().st_size > MAX_BYTES:
                raise DocumentError(f"{path.name}: larger than the {MAX_BYTES // 1024 // 1024} MB limit.")
            doc, state = store.add(path.name, path.read_bytes())
        except DocumentError as error:
            print(f"skipped: {error}", file=sys.stderr)
            failed += 1
            continue
        print(f"{state}: {_line(doc)}")
    print(f"{len(files) - failed} read, {failed} skipped. Run 'docdesk review' to see what needs a person.")
    return 1 if failed and failed == len(files) else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # legacy Windows code pages
    store = Store(args.data_dir)
    cmd = args.command
    if cmd == "add":
        return _add(store, args.paths)
    if cmd == "list":
        print("\n".join(_line(d) for d in store.documents()) or "No documents yet. Try: docdesk add <folder>")
    elif cmd == "review":
        waiting = [d for d in store.documents() if d.status == "needs_review"]
        for d in waiting:
            print(_line(d))
            for problem in d.extraction.problems:
                print(f"       - {problem}")
        print(f"{len(waiting)} document{'s' if len(waiting) != 1 else ''} need a person.")
    elif cmd in ("show", "approve", "correct", "remove"):
        doc = store.get(args.id)
        if doc is None:
            print(f"error: there is no document {args.id}.", file=sys.stderr)
            return 1
        if cmd == "remove":
            store.remove(doc.id)
            print(f"removed {doc.name}")
            return 0
        if cmd == "approve":
            store.approve(doc.id)
            print(f"approved {doc.name}")
            return 0
        if cmd == "correct":
            try:
                changes = dict(c.split("=", 1) for c in args.changes)
                doc = store.correct(doc.id, changes) or doc
            except (ValueError, CorrectionError) as error:
                print(f"error: {error if isinstance(error, CorrectionError) else 'write changes as field=value'}", file=sys.stderr)
                return 1
        _show(doc)
    elif cmd == "ask":
        _print_answer(ask(store.documents(), " ".join(args.question)))
    elif cmd == "totals":
        _print_totals(totals(store.documents(), args.supplier, args.start, args.end, set(args.type) if args.type else None,
                             "in the chosen period"))
    elif cmd == "export":
        text = export_items(store.documents()) if args.items else export_documents(store.documents())
        args.file.write_text(text, encoding="utf-8-sig", newline="")
        print(f"wrote {args.file}")
    elif cmd == "serve":
        from docdesk.server import make_server

        server = make_server(store, args.port)
        print(f"docdesk is open at http://127.0.0.1:{args.port}/  (this computer only; press Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print()
    elif cmd == "mcp":
        try:
            from docdesk.mcp_server import run
        except ImportError:
            print("error: the MCP server needs the extra: pip install 'docdesk[mcp]'", file=sys.stderr)
            return 1
        run(store)
    return 0

