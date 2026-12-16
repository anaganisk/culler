"""Minimal XMP sidecars, shaped like the ones Lightroom and darktable write."""

from __future__ import annotations


def xmp_sidecar(rating: int = 0, label: str | None = None) -> str:
    label_attr = f'\n   xmp:Label="{label}"' if label else ""
    return f"""<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
   xmlns:xmp="http://ns.adobe.com/xap/1.0/"
   xmp:Rating="{rating}"{label_attr}/>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""
