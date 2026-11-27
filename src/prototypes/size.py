#! /usr/bin/env python3

from libzim.reader import Archive
a = Archive("some.zim")
print(a.entry_count)
print(list(a.metadata_keys))
e = a.get_entry_by_id(0)
print(e.path, e.is_redirect)
if not e.is_redirect:
    it = e.get_item()
    print(it.mimetype, it.size)
