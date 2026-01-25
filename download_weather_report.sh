#!/bin/bash

# Get the weather report, and turn it into a 2x2 grid report rather than a 1x4 grid report.
# An optional location can be given as the first argument; when empty, wttr.in auto-detects it.
# An optional 2-letter language code (e.g. sv, en) can be given as the second argument.
location="${1:-}"
lang="${2:-}"
opts="TM"
[[ -n "$lang" ]] && opts="${opts}&lang=${lang}"
curl -s "wttr.in/${location}?${opts}" | awk '
function lindent(s, w, ind,   eff, r) {
  # Indent by "ind" spaces, but relax (shrink) the indent when the word would
  # otherwise overflow the cell; pad the right side to keep the grid aligned.
  eff = ind;
  if (eff + length(s) > w) eff = (length(s) >= w) ? 0 : w - length(s);
  r = w - eff - length(s);
  if (r < 0) r = 0;
  return sprintf("%*s%s%*s", eff, "", s, r, "");
}
BEGIN{
  FS = "│";
  date = "";
  delete headers[""];
  delete content[""];
  is_reading_header = 0;
}
{
  if ($0 ~ /^Weather report: /) {
    print $0;
  }
  if ($0 ~ /^[ ┌─┐├─┼┤]+$/) {
    next;
  }
  pos = match($0, /^[┌─┬┤ ]+([^ ┤├]+ [0-9]{2} [^ ┤├]+)[ ├─┬┐]+$/, arr);
  if (pos != 0) {
    date = arr[1];
    is_reading_header = 1;
    next;
  }
  if (is_reading_header) {
    gsub(/^│[ ]+/, "");
    gsub(/[ ]+│$/, "");
    gsub(/[└─┬┘]+/, "");
    gsub(/[ │]+/, " ");
    split($0, headers, " ");
    is_reading_header = 0;
    for (i = 1; i <= length(headers); i++) {
      content[i] = "";
    }
    next;
  }
  if (!is_reading_header) {
    content[1] = content[1] $2 "\n";
    content[2] = content[2] $3 "\n";
    content[3] = content[3] $4 "\n";
    content[4] = content[4] $5 "\n";
  }
  if ($0 ~ /^[└─┴┘]+$/) {
    print "                        ┌─────────────┐";
    print "┌───────────────────────┤  "  date  " ├───────────────────────┐";
    print "│" lindent(headers[1], 23, 5) "└──────┬──────┘" lindent(headers[2], 23, 5) "│";
    print "├──────────────────────────────┼──────────────────────────────┤";

    len = split(content[1], c1, "\n");
    split(content[2], c2, "\n");
    for (i = 1; i < len - 1; i++) {
      print "│" c1[i] "│" c2[i] "│";
    }

    print "├──────────────────────────────┼──────────────────────────────┤";
    print "│" lindent(headers[3], 30, 5) "│" lindent(headers[4], 30, 12) "│";
    print "├──────────────────────────────┼──────────────────────────────┤";

    len = split(content[3], c3, "\n");
    split(content[4], c4, "\n");
    for (i = 1; i < len - 1; i++) {
      print "│" c3[i] "│" c4[i] "│";
    }
    print "└──────────────────────────────┴──────────────────────────────┘";
  }
}
'
