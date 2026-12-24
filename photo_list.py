"""Cross-platform, scrollable photo listing using prompt_toolkit."""

from pathlib import Path

from prompt_toolkit import Application
from prompt_toolkit.filters import has_focus
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.key_binding.bindings.scroll import scroll_page_down, scroll_page_up
from prompt_toolkit.layout import HSplit, Layout
from prompt_toolkit.search import start_search, stop_search
from prompt_toolkit.widgets import Label, SearchToolbar, TextArea


def create_photo_pager(photos: list[Path]) -> Application[bool]:
    search = SearchToolbar()
    listing = TextArea(
        text="\n".join(f"  {number}. {path}" for number, path in enumerate(photos, 1)),
        read_only=True,
        scrollbar=True,
        wrap_lines=False,
        search_field=search,
    )
    bindings = KeyBindings()
    viewing = has_focus(listing)

    @bindings.add("q", filter=viewing)
    def finish(event: KeyPressEvent) -> None:
        event.app.exit(result=True)

    @bindings.add("c-c")
    def cancel(event: KeyPressEvent) -> None:
        event.app.exit(result=False)

    @bindings.add("/", filter=viewing)
    def find(event: KeyPressEvent) -> None:
        start_search(listing.control)

    @bindings.add("escape", filter=has_focus(search))
    def cancel_search(event: KeyPressEvent) -> None:
        stop_search()

    @bindings.add(" ", filter=viewing)
    @bindings.add("pagedown", filter=viewing)
    def next_page(event: KeyPressEvent) -> None:
        scroll_page_down(event)

    @bindings.add("b", filter=viewing)
    @bindings.add("pageup", filter=viewing)
    def previous_page(event: KeyPressEvent) -> None:
        scroll_page_up(event)

    return Application[bool](
        layout=Layout(
            HSplit([
                Label(f"Found {len(photos)} motion photo(s):"),
                listing,
                search,
                Label(
                    "Arrows: scroll | Space/PgDn: next | b/PgUp: back | "
                    "/: search | q: done | Ctrl-C: cancel"
                ),
            ]),
            focused_element=listing,
        ),
        key_bindings=bindings,
        full_screen=True,
    )
