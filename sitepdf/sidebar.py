"""Sidebar tree shared by all site profiles."""
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class NavNode:
    title: str
    url: str | None
    children: list["NavNode"] = field(default_factory=list)


def count_links(nodes: list[NavNode]) -> int:
    total = 0
    for node in nodes:
        if node.url is not None:
            total += 1
        total += count_links(node.children)
    return total


def sidebar_urls(nodes: list[NavNode]) -> list[str]:
    urls = []
    for node in nodes:
        if node.url is not None:
            urls.append(node.url)
        urls.extend(sidebar_urls(node.children))
    return urls


def prune_to_scope(nodes: list[NavNode],
                   allows: Callable[[str], bool]) -> list[NavNode]:
    pruned = []
    for node in nodes:
        url = node.url if node.url is not None and allows(node.url) else None
        children = prune_to_scope(node.children, allows)
        if url is None and not children:
            continue
        pruned.append(NavNode(node.title, url, children))
    return pruned
