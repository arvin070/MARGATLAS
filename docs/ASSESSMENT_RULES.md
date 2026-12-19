# M13 assessment decision rules

Generated from `processing/src/margatlas/assessment/rules.py` (`margatlas assess rules`); the test suite fails
if this file and the code differ. Thresholds are provisional screening thresholds for review ordering - not
standards, crash probabilities, certified safety scores or speed limits. Every recommendation is pending
engineer review; qualified engineers retain final approval.

## Severity

| Rule | Applies to | Input | Rule | Why |
|---|---|---|---|---|
| `S-POT-SIZE` | pothole | estimated pothole width = box width (px) x range (m) / focal length (px) from the best-evidence detection | < 0.3 m low; 0.3-0.6 m moderate; >= 0.6 m high; not assessable without a range | larger potholes cause larger wheel drops; width is the observable size proxy (depth is not measured) |
| `S-POT-IMPACT` | pothole, pothole_candidate_imu | |vertical acceleration peak| of the matched M11 event (m/s2) | < 3 low; 3-6 moderate; >= 6 high; not assessable without a matched event or with a poor mount | felt impact; vehicle- and mount-specific, never IRI |
| `S-CLUSTER` | pothole, cracks | number of same-family hazards within +-50 m chainage | >= 3 -> at least moderate; fewer -> no severity information (not assessable by itself) | clusters indicate progressive failure |
| `S-CRACK-TYPE` | cracks | crack class | alligator moderate; longitudinal / transverse low | alligator cracking indicates structural fatigue |
| `S-ROUGH` | rough_surface | mean speed-normalised vibration index (M11) | < 3 low; 3-5 moderate; >= 5 high | relative roughness for this vehicle and mount (not IRI) |
| `S-HUMP` | speed_breaker_candidate | |vertical acceleration peak| (m/s2) | >= 6 high (harsh); otherwise moderate | harsh humps unsettle two-wheelers; marking/signing not assessed |
| `S-NARROW` | narrow_road_section, local_road_constriction | minimum carriageway width (M08) | < 3.75 m high (single-lane width); 3.75-5.5 m moderate (intermediate lane); constriction drop >= 1.5 m high else moderate | IRC lane-width classes; opposing traffic and two-wheelers share a narrow carriageway |
| `S-EDGE` | edge_failure_candidate | share of M08 cross-sections rejected for irregular / discontinuous edges in a 20 m bin (>= 5 attempts) | >= 0.6 high; >= 0.4 moderate | ragged or broken edges; occlusions can cause the same signature (low measurement confidence) |
| `S-SHOCK` | surface_shock_unclassified | - | low (unclassified) | type unknown: inspect only if repeated |

## Measurement Confidence

| Rule | Applies to | Input | Rule | Why |
|---|---|---|---|---|
| `M-CONF` | all | measurement sources | size: 0.8 if range <= 15 m else 0.5, x 0.7 if the detector is unvalidated; impact: mount weight (good 1, acceptable 0.7, poor 0.3); width: 1 - sigma / 0.5 m; edge: 0.3; vibration index: mount weight; mean of available sources, 0.2 if none | how far the severity numbers can be trusted, independent of whether the hazard exists |

## Vru

| Rule | Applies to | Input | Rule | Why |
|---|---|---|---|---|
| `V-2W-PATH` | surface hazards | lateral offset from the travelled path and carriageway width | two-wheeler relevance HIGH if the hazard lies in the left 1.5 m of the carriageway (Indian traffic keeps left; two-wheelers ride there) or the vehicle's wheel path (P_hit >= 0.5); otherwise MODERATE; unknown -> UNKNOWN | two-wheeler riders are most exposed to potholes, edges and humps |
| `V-2W-GEOM` | narrow, edge failure, shoulder | - | two-wheeler relevance HIGH | squeezing and edge drops affect two-wheelers first |
| `V-PED-NEAR` | all | bus stop / pedestrian crossing / footpath observations (M07/M10) within +-50 m chainage | pedestrian relevance HIGH near bus stops or crossings; MODERATE on narrow roads with no footpath observed in the segment; otherwise LOW | pedestrians concentrate at stops and crossings |

## Priority

| Rule | Applies to | Input | Rule | Why |
|---|---|---|---|---|
| `P-SCORE` | all | severity, VRU relevance, detection confidence, extent, measurement confidence | severity high 40 / moderate 25 / low 10 / not assessable 15; VRU two-wheeler high 15 / moderate 7, pedestrian high 10 / moderate 5 (max 25); 15 x detection confidence (camera/IMU) or 15 for geometry; extent (cluster / length) 0-10; 10 x measurement confidence. Levels P1 >= 70, P2 >= 50, P3 >= 30, else P4 | inspection ordering only - not a risk rating, crash probability or certified score |

## Recommendation

| Rule | Applies to | Input | Rule | Why |
|---|---|---|---|---|
| `R-SURFACE` | surface_repair_inspection | assessed surface hazards | pothole / crack / rough surface with severity >= moderate, or any pothole cluster | inspect and plan repair; engineer decides |
| `R-EDGE` | road_edge_restoration | edge failure candidates; longitudinal cracks in the outer 0.5 m | any edge failure candidate with severity >= moderate | edge breaks expose two-wheelers to drops |
| `R-SHOULDER` | shoulder_improvement | M08 shoulder status, width, edge failures | segment with carriageway < 5.5 m and no paved shoulder detected, or an edge failure candidate | a usable shoulder gives two-wheelers and pedestrians space |
| `R-DRAIN` | drainage_inspection | pothole density, drains/culverts observed | >= 3 potholes within 100 m (waterlogging indicator), stating whether any drain/culvert was observed in the segment | pothole clusters often follow water ingress; water itself is not observed |
| `R-SIGN` | signboard_inspection | speed-breaker candidates and narrow sections; signboards observed (M07/M10) | no signboard observed in the 150 m approach of a hump candidate or a narrow section | warning signs before humps and constrictions; MARGATLAS cannot read sign content |
| `R-PED` | pedestrian_infrastructure_review | bus stops, crossings, footpaths; hazards near them | bus stop without footpath or crossing observed within +-50 m, or a high-severity hazard within 50 m of a bus stop / crossing, or a narrow road without footpath observed | visible pedestrian provision near stops and narrow roads |
| `R-VIS` | visibility_improvement_assessment | streetlights observed (operation not assessed), pedestrian assets | segment with bus stops / crossings and no streetlight observed within +-100 m of them | lighting at pedestrian points; daytime surveys cannot assess lamp operation |
| `R-SPEED` | professional_speed_management_review | survey speeds (M04), narrow sections, pedestrian assets, hump candidates | survey vehicle speed >= 11.1 m/s (40 km/h) within +-100 m of a bus stop / crossing or a high-severity narrow section, or >= 2 hump candidates within 300 m | a professional review of speed management; no speed limit is set or implied |

