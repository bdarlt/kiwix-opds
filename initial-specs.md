# OPDS Server for Kiwix

## Pain Points

AI says that kiwix-server has an OPDS server. This is a lie worthy of Kant.
kiwix-server has an OPDS feed of containers: the Zim files and changes to them.
But it doesn't point at books.

What I want, however, is a OPDS feed that points at all the books in the kiwix
library that is installed. EPUB, Mobi, PDF, and whatever other formats make
sense. Why? Because I want to point an ereader at this feed, and have it find
and make available all the books.

## My Desires

- An ereader can find books in my Kiwix library
- An OPDS skeleton can be made. Possibly with a sub-optimal meta data availability
  - This is a tradeoff for being able to make the OPDS feed quickly
- The OPDS skeleton can be enriched using processes that will take more time
  - Covers
  - Metadata - ISBN, Author, Title, Publisher, Year of Publication, etc
- Moon+ Reader, and Librera can both understand and use the OPDS feed

## Guess At Solution

To make a "real" OPDS feed, we want lots of meta data. But that takes
interacting in a meaningful way with the Zim files. Which takes time. And I'm an
impatient bastard.

I see a two phase construction of the data the OPDS server will need. One to get
us up and running. The second, to make the OPDS feed pretty.

### Pass 1 - Skeleton OPDS:

- Zim files allegedly have the mime/content type of what's in the Zim file super
  easy to read. If nothing intrests us, skip.
  - Record the boring files. So we can keep skipping them.
- I'm told that dumping the filenames from the zim files should be super fast as well
  - Dump other information now, if and only if doing so would not appriciably increase time with file open.
- If we need a title, but don't have one now. We can take a guess from the file name.

### Pass 2 - Enrichment

I'm not sure what all OPDS wants and can have optionally. I'm also not sure
what's available from within the Zim files.

This is the `adventure` part of this whole endeavor.

What I expect we'll need for OPDS bliss:

- Title
- Summary
- Author
- Year of Publication (or Date)
- Publisher
- Front Cover
- License
- Download link
- Facets and groups for dividing up the data

Since this is already with books that can be freely downloaded. We don't need or
want to borrow, or buy. Download only. Unless there is a compelling reason to
"borrow", which I can't think of one.

## OPDS Server

This is the part I thought about least. For size constraints, secure running,
and efficiency I had thought to use Go or Rust. I'm strongest in Python, but
Python is a resource hog. And with AI, Rust seems doable.

## Out of Scope

- I'd love to merge this into the Kiwix repo, but not my first order of business
- Making a dynamic service - kiwix-server doesn't notice new files until restart.
  This can do the same.
- OPDS server capable of writing - only consider if this makes things easier

## Open Questions

- The collections will be mostly English. But Spanish and other languages can
  and will be included. How do we enable filters by langauge? Is that always a
  facet?
- Do we group only by zim files? Do we group by Zim at all, or by other things?
- How do we inject genere into this? And at least fiction/non-fiction?
- THere are different kinds of OPDS feeds. What's the difference? What do want
  use?
- AI suggested SQLite. I had previously thought text files (JSON, YAML, XML)
  - Avro, Parquet or other binary format could work.
  - Mostly I had thought "Could be pre-package something for the disc and a thin
    client serves it up?
- My instinct initially was "Python, baby!". But now... should the two pass
  scanner be C++ and the server be go or rust? Because I want speed, runtime
  performance and small sizes.
