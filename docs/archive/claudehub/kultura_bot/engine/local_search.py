"""Request-scoped discovery for gateways without hosted tool search."""
import copy
import json
import re

from kultura_bot import settings

SEARCH_NAME = 'kultura_find_tools'
PAGE = 100
COMPACT_PAGE = 16
COMPACT_DESC_MAX = 160
COMPACT_RECENT_MAX = 32
MAX_FUNCTIONS = 127  # One additional slot is reserved for discovery.
SEARCH = {
    'name': SEARCH_NAME,
    'description': 'Find tools by words or word stems in names, descriptions and parameters. '
                   'Words are alternatives. An empty query lists the entire permitted catalogue. '
                   'Pages contain up to 100 matches; use next_offset for the next page. Matching functions become available on the next step.',
    'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}, 'offset': {'type': 'integer', 'minimum': 0}},
                   'required': ['query'], 'additionalProperties': False},
}


class Catalogue:
    def __init__(self, definitions, *, compact=False):
        self.compact = compact
        self._tools = {}
        self._recent = []
        self._always = set()
        for tool in definitions:
            if str(tool.get('type', '')).startswith('tool_search'):
                continue
            name = tool['name']
            if name in settings.HIDDEN_TOOLS:
                continue
            if name == SEARCH_NAME or name in self._tools:
                raise ValueError('Duplicate or reserved tool name')
            self._tools[name] = {
                'name': name, 'description': tool.get('description', ''),
                'parameters': copy.deepcopy(tool['input_schema']),
            }
            if not tool.get('defer_loading'):
                self._always.add(name)
        if compact and len(self._tools) > MAX_FUNCTIONS and len(self._always) >= MAX_FUNCTIONS:
            # Even an oversized initial catalogue must leave room to discover the remaining functions.
            self._always = set([name for name in self._tools if name in self._always][:MAX_FUNCTIONS - 1])
        self._loaded = set(self._always)

    def search(self, query, offset=0):
        if not isinstance(query, str):
            raise ValueError('Search query must be a string')
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError('Invalid search offset')
        words = re.findall(r'\w+', query.casefold())
        matches = []
        for name, tool in self._tools.items():
            haystack = json.dumps(tool, ensure_ascii=False).casefold()
            if not words or any(word in haystack for word in words):
                matches.append({'name': name, 'description': tool['description']})
        if self.compact:
            wanted = query.strip().casefold()
            matches.sort(key=lambda hit: hit['name'].casefold() != wanted)
        return self._page(matches[offset:], len(matches), offset)

    def _page(self, matches, count, offset):
        size = COMPACT_PAGE if self.compact else PAGE
        page = matches[:size]
        if self.compact:
            page = [{'name': m['name'], 'description': m['description'][:COMPACT_DESC_MAX]} for m in page]
        self.load(m['name'] for m in page)
        return {'matches': page, 'count': count, 'next_offset': offset + size if offset + size < count else None}

    def load(self, names):
        for name in names:
            if name in self._tools and (not self.compact or name not in self._always):
                if name in self._recent:
                    self._recent.remove(name)
                self._recent.append(name)
        keep = max(1, MAX_FUNCTIONS - len(self._always))
        if self.compact:
            keep = min(keep, COMPACT_RECENT_MAX)
        self._recent = self._recent[-keep:]
        self._loaded = self._always | set(self._recent)

    def chat_tools(self):
        finder = SEARCH
        if self.compact:
            finder = dict(SEARCH, description=SEARCH['description'].replace('100', str(COMPACT_PAGE)))
        return [{'type': 'function', 'function': copy.deepcopy(tool)}
                for tool in [finder, *(t for n, t in self._tools.items() if n in self._loaded)]]

    def can_call(self, name):
        return name in self._loaded

    def restore(self, history):
        """Keep signed assistant blocks and executed results. Repage only our own discovery receipts."""
        if not self.compact:
            raise ValueError('restore() applies only to a compact Catalogue')
        searches = {}
        projected = []
        for message in history:
            blocks = message.get('content')
            if isinstance(blocks, list) and message['role'] == 'assistant':
                for block in blocks:
                    if block.get('type') == 'tool_use':
                        if block['name'] == SEARCH_NAME:
                            searches[block['id']] = block.get('input') or {}
                        else:
                            self.load([block['name']])
            elif isinstance(blocks, list) and message['role'] == 'user':
                revised = []
                for block in blocks:
                    args = searches.pop(block.get('tool_use_id'), None) if block.get('type') == 'tool_result' else None
                    if isinstance(args, dict) and not block.get('is_error'):
                        block = self._restore_page(block, args)
                    revised.append(block)
                if any(a is not b for a, b in zip(blocks, revised)):
                    message = dict(message, content=revised)
            projected.append(message)
        return projected

    def _restore_page(self, block, args):
        content = block.get('content')
        if not isinstance(content, list) or len(content) != 1 or content[0].get('type') != 'text':
            return block
        try:
            page = json.loads(content[0]['text'])
            matches, count, offset = page['matches'], page['count'], args.get('offset', 0)
            if not isinstance(matches, list) or type(count) is not int or type(offset) is not int or min(count, offset) < 0:
                return block
            if all(isinstance(m, dict) and m.get('name') in self._tools and isinstance(m.get('description'), str)
                   for m in matches[:COMPACT_PAGE]):
                compact = self._page(matches, count, offset)
            else:
                compact = self.search(args['query'], offset)
        except (ValueError, KeyError, TypeError):
            return block
        return dict(block, content=[dict(content[0], text=json.dumps(compact, ensure_ascii=False))])
