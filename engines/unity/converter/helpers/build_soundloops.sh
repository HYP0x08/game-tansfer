#!/bin/zsh
# Build the loop finder, which finds looping sounds that drop out at every repeat (Command Line Tools only; Xcode is not
# needed). See soundloops.c for what it does.
# Output: tools/soundloops/soundloops (tools/ is not tracked).
#   zsh converter/helpers/build_soundloops.sh
set -eu
here=${0:A:h}
root=${here:h:h}
out=$root/tools/soundloops
mkdir -p $out
clang -O2 -arch arm64 -mmacosx-version-min=11.0 -Wall -Wextra $here/soundloops.c -o $out/soundloops
print "built $out/soundloops"
