/** Acme's best-case driver resources for the run's delivery day and
 *  commodity. `sheet` is the
 *  workbook's routing-day tab ("Sunday Routing" holds Monday's deliveries).
 *  `applied` is false with a `reason` when the run has no delivery day or
 *  commodity the workbook covers. */
export interface StaffingDefaults {
  applied: boolean;
  resource_version: string;
  source_file: string;
  source_sha256: string;
  received_on: string;
  delivery_day?: string | null;
  commodity?: string | null;
  reason?: string;
  label?: string;
  sheet?: string;
  block_title?: string;
  relay_turns?: Record<string, number>;
  direct_doubles_drivers?: Record<string, number>;
  unmapped_drivers?: Record<string, number>;
  areas_not_in_store_groups?: string[];
  notes?: string[];
  /** Counts Acme explained after sending the workbook, one sentence each (the Elko driver on Thursday Grocery). */
  adjustments?: string[];
}

export interface DirectDoublesStaffing {
  direct_doubles_enabled?: boolean;
  direct_doubles_drivers?: Record<string, number>;
  /** Outside Carrier (OC) sleeper-cab doubles drivers by area (48/28 max into Montana; SLC-R35). */
  direct_doubles_oc_drivers?: Record<string, number>;
  direct_doubles_source?: 'disabled' | 'manual' | 'best_case' | 'area_schedule' | 'simulated_nonbinding' | 'unavailable';
  direct_doubles_capacity_assumed?: boolean;
  direct_doubles_assignments?: Record<string, string>;
  direct_doubles_areas?: { area: string; store_count: number; assigned: number }[];
  /** The areas a router lets share a set of direct doubles (one pool; empty is the default and means none; SLC-R07). */
  direct_doubles_shared_areas?: string[];
  relay_turns_source?: 'simulated' | 'best_case' | 'manual';
  staffing_defaults?: StaffingDefaults | null;
  store_groups_source?: string | null;
  store_groups_sha256?: string | null;
  store_groups_policy_version?: string | null;
  store_groups_source_date?: string | null;
}

export interface DcRoutingSession {
  id: string;
  label: string;
  route_groups?: string[];
  boards: string[] | string;
  dispatch: string;
  dispatch_date?: string;
  delivery_date?: string;
  weekday?: string;
  dispatch_window?: [string, string];
  overnight?: boolean;
}

export interface DcProfile {
  id: string;
  label: string;
  short_label: string;
  dc_code: string;
  site: string;
  brand_tag: string;
  program: string;
  cost_center: string;
  rate_card: {
    label: string;
    drive_per_minute: number;
    non_drive_per_minute: number;
    fixed_per_trip: number;
  };
  default_reference: {
    label: string;
    detail: string;
  };
  equipment_summary: string | null;
  features: {
    combo_list: boolean;
    driver_schedule_upload: boolean;
    store_groups: boolean;
    relays: boolean;
    doubles: boolean;
    routing_sessions: boolean;
  };
  sessions: DcRoutingSession[];
  assumptions: string[];
  /** Stores the DC always plans as a layover (Denver), and who said so; empty where there are none. */
  layover_stores?: string[];
  layover_stores_source?: string | null;
  /** Denver: GR50 cross-dock lines at a store with no other Grocery freight are held out of the plan unless a run plans them. */
  crossdock_only?: { route_groups: string[]; default: 'hold' | 'plan'; source: string } | null;
  /** Denver: the cube and weight a 53' is planned to, what a run may set instead, and the cube Acme confirmed. */
  truck_limits?: TruckLimitsInfo | null;
  /** What a run does with a commodity code no rule names: "stop" until a router names its group, or "default_cooler". */
  unknown_commodity_policy?: 'stop' | 'default_cooler';
}

/** The group a router names for a commodity code the DC has no group for. */
export type CommodityGroup = 'fresh' | 'frozen' | 'grocery';

/** A commodity code a DC that stops for unknown codes lists after Parse, with what it carries. */
export interface UnresolvedCommodity {
  code: string;
  lines: number;
  weight_lbs: number;
  cube: number;
}

/** What Plan setup may set about the standard trailer for one run; a plan above `confirmed_cube` says how many routes pass it. */
export interface TruckLimitsInfo {
  /** The cube and weight the DC plans a 53' to unless a run says otherwise. */
  max_cube: number;
  max_weight_lbs: number;
  confirmed_cube: number;
  source: string;
  cube_range: [number, number];
  weight_range: [number, number];
}

export interface DcProfilesResponse {
  default_profile: string;
  profiles: DcProfile[];
  /** True while some question in the catalog is a working assumption; Plan
   *  setup offers its Working assumptions switch only then. */
  working_assumptions_available?: boolean;
}

export interface DcContext {
  profile_id: string;
  label: string;
  short_label: string;
  dc_code: string;
  brand_tag: string;
  program: string;
  routing_session: (DcRoutingSession & {
    route_groups: string[];
    boards: string[];
    dispatch_date: string;
    delivery_date: string;
    weekday: string;
    dispatch_window: [string, string];
    overnight: boolean;
  }) | null;
  equipment_summary: string | null;
  dry_trailer_limit: number | null;
  dry_trailers_used: number | null;
  multi_temp_trailer_limit?: number | null;
  multi_temp_trailers_used?: number | null;
  assumptions: string[];
  reference_sources: { label: string; sha256: string | null }[];
}

export interface StopOrderLine {
  order_id: string;
  commodity_group: string;
  temperature_group: string;
  weight_lbs: number;
  cube: number;
  cases: number;
  pallets?: number | null;
  /** Routable Order Board passthrough fields (Aaron 2026-06-04). */
  commodity_raw?: string | null;
  is_crossdock?: boolean;
  cross_dock_for?: string | null;
  /** Board the line came from (fresh, frozen or grocery); absent on plans
   *  saved before 2026-10-01. Drives the Distributor/mail-with-Frozen check. */
  board_commodity?: string | null;
}

export interface CostLine {
  label: string;
  detail: string;
  amount: number;
}

export interface CostBreakdown {
  lines: CostLine[];
  total: number;
  /** Consolidated sets only: what two separate singles would have cost, and
   *  the saving that justified the merge. */
  vs_singles_usd?: number | null;
  saved_vs_singles_usd?: number | null;
}

export interface RouteStop {
  sequence: number;
  location_code: string;
  location_name: string;
  latitude: number;
  longitude: number;
  arrival_minutes_from_start: number;
  departure_minutes_from_start: number;
  window_close_minutes?: number | null;
  window_margin_minutes?: number | null;
  weight_delivered_lbs: number;
  cube_delivered: number;
  order_ids: string[];
  on_time: boolean;
  /** Per-order detail, populated by the solver so the drill-down drawer
   *  can show case / weight / cube breakdowns per stop without an extra fetch. */
  orders?: StopOrderLine[];
  /** True when any order line at this stop is a cross-dock load. The
   *  route board uses this to render a leading `*` on the stop code. */
  is_crossdock?: boolean;
  /** Distinct downstream stores this stop's XDOCK lines are staged for. */
  cross_dock_for?: string[];
}

export type TrailerBody = 'dry' | 'reefer' | 'multi_temp';

/** One order line, or the part of it, on one trailer of a set. */
export interface TrailerLoadLine {
  order_id: string;
  commodity_group: string;
  commodity_raw?: string | null;
  weight_lbs: number;
  cube: number;
  cases: number;
  /** Part of the routed order line on this trailer; 1 is the whole line. */
  share: number;
}

export interface TrailerLoadStop {
  location_code: string;
  location_name: string;
  weight_lbs: number;
  cube: number;
  cases: number;
  lines: TrailerLoadLine[];
  /** The store's freight also rides on the set's other trailer. */
  split: boolean;
  /** A Boise relay delivers the store on the way, once with both trailers, not on a trailer's own tour. */
  en_route?: boolean;
}

/** What one trailer of a set carries, under its own route number. */
export interface TrailerLoad {
  position: 'lead' | 'pup';
  trailer_config: string;
  route_number?: string | null;
  stops: TrailerLoadStop[];
  weight_lbs: number;
  cube: number;
  cases: number;
  cube_capacity: number;
  /** The most this trailer carries in the set: the lead's limit from Acme, or what the lead leaves for the pup and never more than the lead; a share by length on sets not yet confirmed. */
  weight_limit_lbs: number;
  /** "relay_tour" when a Sundries relay delivers this trailer on its own tour. */
  source: 'planned' | 'relay_tour';
}

export interface Route {
  route_id: string;
  route_number?: string | null;
  /** A set of doubles carries a second number for its pup. */
  pup_route_number?: string | null;
  /** Lead then pup for a set; empty for a single trailer. */
  trailer_loads?: TrailerLoad[];
  /** One route number per relay leg: base, then R, then R1 for Butte. */
  relay_route_numbers?: string[];
  trailer_config: string;
  temperature_group: string;
  stops: RouteStop[];
  total_miles: number;
  total_minutes: number;
  total_weight_lbs: number;
  total_cube: number;
  weight_capacity_lbs: number;
  cube_capacity: number;
  weight_utilization: number;
  cube_utilization: number;
  estimated_cost_usd: number;
  on_time: boolean;
  states_traversed: string[];
  /** Set by the post-solve right-sizing pass when the route was swapped
   *  down to a smaller trailer config. Frontend shows a `↓` pill on the
   *  trailer cell when present. */
  rightsized_from?: string | null;
  /** Wave-slot assignment from the Driver Schedule. `planned_departure`
   *  is "HH:MM"; `wave_slot` is the 0-based ordinal within the wave. All
   *  three are null when no schedule was uploaded. */
  planned_departure?: string | null;
  /** Denver trailer body: dry van, reefer, or multi-temp when Frozen rides
   *  with Fresh. */
  trailer_body?: TrailerBody | null;
  wave_label?: string | null;
  wave_slot?: number | null;
  /** True when any stop on the route carries an XDOCK line. Convenience
   *  flag — per-stop `is_crossdock` is source of truth. */
  has_crossdock?: boolean;
  /** True when this set of doubles was formed by the post-solve doubles
   *  consolidation: two long-haul singles combined onto one set that runs the
   *  line-haul to a break yard and splits to singles for delivery. */
  consolidated_set?: boolean;
  intact_set?: boolean;
  /** Short name of the break yard where a consolidated set splits to singles
   *  (e.g. "Butte", "Sundries"). Null unless `consolidated_set`. */
  break_yard?: string | null;
  /** Paired SLC-to-yard line-haul (Fleet Operations 2026-08-20). This load shares one set
   *  out to `linehaul_yard` with `linehaul_partner_route_id`, then the two
   *  split and each delivers its own stops. Unlike `consolidated_set` the
   *  routes are never merged, so the halves may serve opposite directions.
   *  `linehaul_component_config` is the trailer this load occupies within
   *  `linehaul_set_config`; `linehaul_role` is "lead" (heavier) or "pup". */
  linehaul_partner_route_id?: string | null;
  linehaul_yard?: string | null;
  linehaul_set_config?: string | null;
  linehaul_component_config?: string | null;
  linehaul_role?: string | null;
  /** HOS-driven relay flags (Fleet Operations 2026-07-08). `relay_recommended` when the
   *  route busts a single driver's HOS on the Boise Valley / Montana lane (a
    *  layover would make it late); `relay_applied` when an HOS-qualified turn
    *  entered in Daily Staffing covers it. One driver may contribute multiple
    *  turns; `relay_lane` / `relay_yard` name the lane and hand-off yard. */
  relay_recommended?: boolean;
  relay_applied?: boolean;
  /** True when the relay is provisionally planned under ample-turn capacity. */
  relay_capacity_assumed?: boolean;
  relay_lane?: string | null;
  relay_yard?: string | null;
  relay_artifacts_ready?: boolean;
  relay_driver_count?: number | null;
  relay_max_leg_drive_hours?: number | null;
  relay_distance_source?: string | null;
  relay_block_code?: string | null;
  relay_block_message?: string | null;
  /** Itemized cost math shown in the route detail drawer. */
  cost_breakdown?: CostBreakdown | null;
  /** Layover check outcome: why a layover was kept, or that this route was
   *  re-planned to return the same day. The layover estimate is not in the cost. */
  layover_decision?: string | null;
  /** Butte shift check outcome: why an intact Montana
   *  load was regrouped so its Butte delivery turn fits one shift, or kept. */
  butte_shift_decision?: string | null;
  /** Montana corridor check: why a set was regrouped to
   *  stay in one corridor out of Butte, or why it still crosses corridors. */
  corridor_decision?: string | null;
  /** Frozen last-stop check: why this route's Frozen
   *  store was moved to the last stop, or why it could not be. */
  frozen_last_decision?: string | null;
  /** The router set this stop order by hand; a relay delivery driver keeps it. */
  stop_order_by_router?: boolean;
}

export interface RunSetupStoreSummary {
  location_code: string;
  name?: string | null;
  lines: number;
  cube: number;
  weight_lbs: number;
  due_days?: string[];
  disposition?: string;
}

export interface RunSetupHeldReason {
  label: string;
  lines: number;
  cube: number;
  weight_lbs: number;
  store_count: number;
  stores: string[];
}

export interface RunSetup {
  commodity: string | null;
  commodity_source?: 'selected' | 'board' | string;
  route_commodity: 'fresh' | 'frozen' | 'grocery' | null;
  route_commodity_label: string | null;
  delivery_day: 'sun' | 'mon' | 'tue' | 'wed' | 'thu' | 'fri' | 'sat' | null;
  delivery_day_label: string | null;
  delivery_day_source?: 'selected' | 'board' | string;
  delivery_dates: string[];
  route_number_prefix: string | null;
  schedule: null | {
    label: string;
    mode: 'flag' | 'leave_out' | string;
    commodities: string[];
    store_count: number;
    applied: boolean;
    not_due_stores: RunSetupStoreSummary[];
    kept_by_request: string[];
    not_listed_stores: string[];
    missing_sheets: string[];
  };
  include_stores: string[];
  input_lines: number;
  kept_lines: number;
  held: {
    lines: number;
    cube: number;
    weight_lbs: number;
    store_count: number;
    by_reason: Record<string, RunSetupHeldReason>;
  };
  notes: string[];
}

export interface EngineSolveSummary {
  total_miles: number;
  total_routes: number;
  total_cost_usd: number;
  manual_edits: number;
  undo_count?: number;
  last_edit_label?: string | null;
  can_reset?: boolean;
}

export interface ExceptionItem {
  severity: 'INFO' | 'WARNING' | 'VIOLATION';
  code: string;
  message: string;
  route_id?: string | null;
  location_code?: string | null;
  acknowledged?: boolean;
  acknowledged_reason?: string | null;
  acknowledged_at?: string | null;
}

export interface NaiveBaseline {
  total_routes: number;
  total_miles: number;
  total_cost_usd: number;
  mode?: string;
  description?: string;
  cost_breakdown?: {
    miles_cost?: number;
    stop_cost?: number;
    fixed_cost?: number;
    total?: number;
  };
  rate_card?: {
    drive_per_minute?: number;
    non_drive_per_minute?: number;
    fixed_per_trip?: number;
    per_mile?: number;
    per_stop?: number;
    fixed_per_route?: number;
  };
  options?: Record<string, number | string | boolean>;
}

export interface SplitFinding {
  location_code: string;
  location_name?: string;
  route_ids: string[];
  temperature_group?: string;
  total_weight_lbs: number;
  total_cube: number;
  total_cases?: number;
  reason: string;
  smallest_chunk_cube?: number;
}

export interface OversizeSetOpportunity {
  location_code: string;
  location_name?: string | null;
  route_ids: string[];
  temperature_group?: string | null;
  trailer_config: string;
  total_weight_lbs: number;
  total_cube: number;
  cube_capacity: number;
  weight_capacity_lbs: number;
  cube_over: number;
  cube_over_pct: number;
  routes_saved: number;
}

export interface MultiTempDelivery {
  location_code: string;
  location_name?: string;
  temperature_groups: string[];
  route_ids: string[];
}

export interface PlanReadiness {
  status: 'action_required' | 'confirmation_required' | 'relay_artifacts_required' | 'release_ready';
  release_ready: boolean;
  action_route_ids: string[];
  violation_checks: number;
  provisional_relay_route_ids: string[];
  relay_artifact_route_ids: string[];
  acknowledged_checks?: number;
}

export interface RouteDepot {
  location_code: string;
  location_name: string;
  latitude: number;
  longitude: number;
}

/** How hard a run searches: one start, or several with the best plan kept. */
export type SearchEffort = 'standard' | 'thorough';

/** One search of a Thorough run (the standard one or a variation) and the plan it gave. */
export interface SearchCandidate {
  name: string;
  routes: number;
  cost_usd: number;
  violations: number;
  chosen: boolean;
}

export interface SearchReport {
  effort: SearchEffort;
  starts: number;
  candidates: SearchCandidate[];
  /** Why the search ran differently than asked, when it did. */
  note?: string | null;
}

/** A working assumption the plan relies on, with the routes it touched. */
export interface AssumptionApplied {
  id: string;
  question_id: string;
  title: string;
  summary: string;
  route_ids: string[];
}

export interface OptimizationResult {
  /** Origin used by the solver; absent only on historical results. */
  depot?: RouteDepot | null;
  relay_policy_version?: string | null;
  commodity_mixing_policy?: 'open' | 'bulkhead';
  cost_model?: 'legacy' | 'per_minute';
  cost_center?: string;
  dc_context?: DcContext | null;
  routes: Route[];
  run_setup?: RunSetup | null;
  engine_solve?: EngineSolveSummary | null;
  exceptions: ExceptionItem[];
  considerations: string[];
  relaxed_constraints: string[];
  total_routes: number;
  total_miles: number;
  total_cost_usd: number;
  average_weight_utilization: number;
  average_cube_utilization: number;
  naive_baseline: NaiveBaseline;
  savings_usd: number;
  savings_percent: number;
  solver_status: string;
  solve_seconds: number;
  splits?: SplitFinding[];
  oversize_set_opportunities?: OversizeSetOpportunity[];
  multi_temp_deliveries?: MultiTempDelivery[];
  yard_linehaul_opportunities?: {
    yard: string;
    set_config: string;
    component_config: string;
    current_single_routes: number;
    current_route_ids: string[];
    total_weight_lbs: number;
    total_cube: number;
    minimum_sets_by_aggregate_capacity: number;
    downstream_trailers_available: number;
    requires_downstream_repack: boolean;
    estimated_linehaul_miles_saved: number;
    estimated_linehaul_cost_saved_usd: number;
  }[];
  warnings?: string[];
  /** Doubles-consolidation summary: how many sets of doubles were formed by
   *  combining long-haul singles, and the modelled saving vs running them
   *  separately. Both 0 when nothing consolidated. */
  doubles_sets?: number;
  doubles_savings_usd?: number;
  /** Backend-owned release gate. Optional only for compatibility with
   *  previously persisted results created before this field existed. */
  readiness?: PlanReadiness;
  /** How the plan was searched; absent on results from before the search choice. */
  search_report?: SearchReport | null;
  /** Working assumptions this plan relies on; absent or empty when none applied. */
  assumptions_applied?: AssumptionApplied[];
}

export interface MatrixUsage {
  cold_cache_transactions: number;
  attempted_transactions: number;
  matrices?: { name: string; locations: number; cache_hit: boolean; used_azure_maps: boolean }[];
}

export interface OptimizeResponse {
  session_id: string;
  run_setup?: RunSetup | null;
  held_orders_count?: number;
  distance_source?: string;
  matrix_usage?: MatrixUsage;
  scenario?: string;
  input_context?: {
    store_groups_source?: string | null;
    store_groups_sha256?: string | null;
    store_groups_policy_version?: string | null;
    store_groups_source_date?: string | null;
    cost_model?: 'legacy' | 'per_minute';
    cost_center?: string;
    dc_profile?: string;
    cost_rate_card?: { name: string; drive_per_minute: number; non_drive_per_minute: number; fixed_per_trip: number; source: string };
    commodity_mixing_policy?: 'open' | 'bulkhead';
    combo_eligible_list_applied?: boolean;
    driver_schedule_source: 'best_case_default' | 'uploaded' | 'sample_scenario' | 'none';
    driver_schedule_label: string;
    customer_acceptance_ready: boolean;
    best_case_resources?: StaffingDefaults;
    /** The commodity codes a router named for this plan, and the group each was planned in. */
    commodity_groups_named?: (UnresolvedCommodity & { group: CommodityGroup; label: string })[];
  } | null;
  result: OptimizationResult;
  /** Set by /api/mark-paired. Routes currently flagged as paired-driver / team. */
  paired_route_ids?: string[];
  /** Set by /api/mark-paired. Routes that solo-fail HOS and could be paired. */
  candidate_route_ids?: string[];
  /** Set by /api/mark-paired. The team cap (hours) used for paired routes. */
  paired_cap_hours?: number;
}

export interface ChatMessage {
  role: 'user' | 'agent';
  content: string;
}

export interface ScenarioInfo {
  key: string;
  label: string;
  blurb: string;
  highlights: string[];
}

/** One parsed order line, surfaced by GET /api/orders/{sid} so the
 *  side-pane can render the Routable Order Board alongside the route
 *  table without re-uploading the workbook. Mirrors the backend
 *  `Order.model_dump()` shape (Pydantic JSON mode). */
export interface RawOrder {
  order_id: string;
  location_code: string;
  commodity_group: string;
  temperature_group: string;
  weight_lbs: number;
  cube: number;
  cases: number;
  is_crossdock: boolean;
  order_source: string;
  order_date: string;            // ISO date
  required_delivery_date: string; // ISO date
  // ROB passthrough — may be null on legacy CSV inputs
  commodity_raw?: string | null;
  cross_dock_for?: string | null;
  order_group?: string | null;
  routed?: boolean;
  district?: string | null;
  state?: string | null;
  pallets?: number | null;
  comments?: string | null;
  held_reason?: string | null;
  held_reason_label?: string | null;
}

export interface OrdersResponse {
  session_id: string;
  summary: {
    n_orders: number;
    unique_destinations: number;
    crossdock_count: number;
    routed_count: number;
    order_groups: { key: string; count: number }[];
    districts: { key: string; count: number }[];
    states: { key: string; count: number }[];
    top_destinations: { location_code: string; count: number }[];
    held_count?: number;
  };
  orders: RawOrder[];
  held_orders?: RawOrder[];
}

// ── Relay routing (v1 decomposition) — POST /api/relay/{sid} ──────────────
export interface RelayNode {
  code: string;
  name: string;
  role: 'DC' | 'MEET' | 'YARD' | 'STORE' | 'HANDOFF';
  latitude: number;
  longitude: number;
}

export interface RelayDeliveryTour {
  trailer_index: number;
  trailer_config: string;
  stops: RouteStop[];
  start_minutes_from_start: number;
  end_minutes_from_start: number;
  miles: number;
  drive_minutes: number;
  /** Stores of this trailer delivered on the way, once with both trailers, not on this tour. */
  en_route_codes?: string[];
}

export interface RelayLeg {
  index: number;
  role: 'LINEHAUL' | 'DELIVERY' | 'RELAY_DELIVERY';
  driver_label: string;
  trailer_config: string;
  origin: RelayNode;
  destination: RelayNode;
  via?: RelayNode[];
  path?: RelayNode[];
  delivery_tours?: RelayDeliveryTour[];
  start_minutes_from_start?: number;
  waiting_minutes?: number;
  stops: RouteStop[];
  miles: number;
  minutes: number;
  drive_hours: number;
  within_hos: boolean;
  est_cost_usd: number;
  notes?: string | null;
}

export interface RelayPlan {
  topology_version?: string | null;
  source_route_id: string;
  lane_name: string;
  temperature_group: string;
  trailer_config: string;
  meet_point: RelayNode;
  satellite_yard: RelayNode;
  legs: RelayLeg[];
  n_drivers: number;
  total_miles: number;
  total_cost_usd: number;
  original_miles: number;
  original_cost_usd: number;
  original_drive_hours: number;
  max_leg_drive_hours: number;
  fits_hos: boolean;
  fits_windows?: boolean;
  on_duty_cap_hours?: number;
  notes: string[];
}

export interface RelayResult {
  plans: RelayPlan[];
  considered_route_ids: string[];
  eligible_route_ids: string[];
  solo_cap_hours: number;
  distance_source: string;
  assumptions: string[];
  open_questions: string[];
}

export interface RelayResponse {
  session_id: string;
  summary: string;
  relay: RelayResult;
}

// ─── Questions tab (GET /api/open-questions) ─────────────────────────────
export type OpenQuestionDc = 'slc' | 'denver' | 'all';
export type OpenQuestionPriority = 'blocking' | 'important' | 'helpful';
export type OpenQuestionStatus = 'open' | 'partially_answered' | 'answered';

/** A reply to a question's assumption: "That's right" or "Not right". */
export type OpenQuestionStance = 'confirm' | 'reject';

/**
 * What the pilot assumes while the question is open. `working` applies a less
 * cautious reading than the confirmed rules, flags every route it touches and
 * can be turned off in Plan setup; `unconfirmed_default` is a default the pilot
 * already plans with that may flatter plans if the real rule is stricter.
 */
export type OpenQuestionAssumptionKind = 'working' | 'unconfirmed_default';

export interface OpenQuestionAssumption {
  kind: OpenQuestionAssumptionKind;
  /** YYYY-MM-DD */
  since: string;
  effect: string;
  if_wrong: string;
  /** Identifier of the Plan setup switch; internal, not shown. */
  switch?: string | null;
}

/** An answer received outside the app (email or call) and how the pilot applies it. */
export interface OpenQuestionRecordedAnswer {
  answered_by: string;
  answered_on: string;
  answer: string;
  applied: string;
}

/** The kind of answer one open part needs: free text, a yes or no, or one of a few choices. */
export type OpenQuestionPartKind = 'text' | 'yes_no' | 'choice';

/** One thing still open on a partly answered question, asked on its own. */
export interface OpenQuestionPart {
  ask: string;
  kind: OpenQuestionPartKind;
  /** The choices of a `choice` part; the page adds "Something else" itself. */
  options?: string[];
  /** A prompt for the free text, or for the detail beside a yes or no or a choice. */
  hint?: string | null;
}

export interface OpenQuestionExample {
  caption: string;
  table?: { columns: string[]; rows: string[][] } | null;
  image?: string | null;
  alt?: string | null;
  note?: string | null;
}

export interface OpenQuestionAttachment {
  id: string;
  name: string;
  content_type: string;
  size: number;
  kind: 'image' | 'document';
}

export interface OpenQuestionResponse {
  id: string;
  question_id: string;
  author_name: string;
  author_org: string | null;
  answer: string;
  topic?: string | null;
  /** Set when the reply confirms or rejects the question's assumption. */
  stance?: OpenQuestionStance | null;
  attachments?: OpenQuestionAttachment[];
  created_at: string;
  catalog_version: string;
  completes_question?: boolean;
}

export interface OpenQuestion {
  id: string;
  short_id: string;
  dc: OpenQuestionDc;
  topic: string;
  title: string;
  user_answered?: boolean;
  priority: OpenQuestionPriority;
  status: OpenQuestionStatus;
  question: string;
  context: string[];
  current_assumption: string;
  impact: string;
  /** Present when the pilot plans on a working assumption or an unconfirmed default. */
  assumption?: OpenQuestionAssumption | null;
  /** What is still open: always on a partly answered question, and on an open one that asks for several separate things. */
  remaining?: OpenQuestionPart[];
  examples: OpenQuestionExample[];
  quick_answers: string[];
  related: string[];
  /** Ids of earlier questions folded into this one; their links and answers now belong here. */
  merged?: string[];
  source: string;
  legacy_ref?: string | null;
  recorded_answer?: OpenQuestionRecordedAnswer | null;
  responses: OpenQuestionResponse[];
}

export interface OpenQuestionFeedback {
  id: string;
  title: string;
  prompt: string;
  suggestions: string[];
  topics: string[];
  responses: OpenQuestionResponse[];
}

export interface OpenQuestionAttachmentPolicy {
  enabled: boolean;
  max_files: number;
  max_file_mb: number;
  max_total_mb: number;
  accept: string[];
  types: string[];
}

export interface OpenQuestionsResponse {
  schema_version: string;
  updated: string;
  intro: string;
  glossary: { term: string; definition: string }[];
  feedback?: OpenQuestionFeedback | null;
  questions: OpenQuestion[];
  /** Question ids, most important first. Within a severity the page lists questions in this order. */
  importance_order?: string[];
  response_count: number;
  attachment_policy?: OpenQuestionAttachmentPolicy;
}

export interface OpenQuestionAnswerInput {
  author_name: string;
  author_org?: string;
  answer: string;
  topic?: string;
  /** "confirm" needs no answer text; "reject" needs text saying what is different. */
  stance?: OpenQuestionStance;
  files?: File[];
}
