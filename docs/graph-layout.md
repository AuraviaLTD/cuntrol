# Size-aware project circle

The overview keeps every project and task visible. Layout is deterministic and
uses the browser's measured, padded label rectangles, including the node hit area.

1. Pack each project's children locally into upright rows/columns. A group is
   indivisible: children are never offered spare slots in another project's area.
2. Compare up to 12 column capacities against the current viewport. Each candidate
   reserves its complete project rectangle, not just the child point positions.
3. Balance the measured group heights between the left and right halves. Arrange
   larger groups near the equator, smaller groups toward the poles. Stable record
   IDs break ties and order children, independently of unread state and status.
4. Allocate consecutive vertical intervals from those heights. The resulting hub
   coordinates are `(±sqrt(R²−y²), y)`, where `R=max(hypot(y, gutter))`. All hubs
   remain on one true circle; angular gaps depend on the child groups' space needs.
   The gutter and disjoint vertical intervals keep complete group rectangles apart.
5. Choose the candidate requiring the least zoom-out. The children extend to the
   outside of their hub on the corresponding half, keeping text horizontal.
6. Route membership branches in the group's outer gaps. Explicit dependency arrows
   remain independent directed edges, prerequisite to dependent.

The construction adapts the bottom-up subtree-footprint principle used by
[radial tree layouts](https://docs.yworks.com/yfiles-html/api/RadialTreeLayout/).
A strict radial wedge for every upright label wastes too much space on a wide,
shallow viewport, so this implementation allocates actual rectangular groups and
weighted vertical intervals on the circle instead. Sector metadata describes the
hub neighborhoods; it is not a clipping boundary for labels.

Fitted views replan after viewport changes. A manually zoomed/panned camera is
preserved. Tests cover unequal and dominant projects, measured browser labels,
whole-group separation, one/two projects, shuffled input and status-only updates.
