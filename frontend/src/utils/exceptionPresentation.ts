import type { ExceptionItem } from '../types';

const EXCEPTION_LABELS: Record<string, string> = {
  MAX_STOPS_EXCEEDED: 'Stops over trailer maximum',
  CUBE_OVER_CAPACITY: 'Cube over capacity',
  CUBE_NEAR_CAPACITY: 'Cube near capacity',
  WEIGHT_OVER_CAPACITY: 'Weight over capacity',
  WEIGHT_NEAR_CAPACITY: 'Weight near capacity',
  DELIVERY_LATE: 'Delivery late',
  WINDOW_AT_RISK: 'Delivery-window risk',
  LOW_UTILIZATION: 'Low utilization',
  LONG_INTER_STOP_HOP: 'Long inter-stop drive',
  OPPOSING_DIRECTION_CLUSTER: 'Opposing-direction cluster',
  GLACIER_TRUCK_ROUTE: 'Glacier truck-route review',
  LCB_OFF_INTERSTATE: 'LCV retail access unverified',
  LAYOVER_REQUIRED: 'Relay or re-cluster required',
  HOS_RECLUSTER_REQUIRED: 'Deliveries past HOS',
  LAYOVER_SUGGESTED: 'Driver-hours margin',
  LAYOVER_AFTER_DELIVERY: 'Layover after last delivery',
  DRIVER_HOURS_EXCEEDED: 'Solo-driver hours exceeded',
  ON_DUTY_WINDOW_EXCEEDED: '14-hour duty window exceeded',
  HOS_RELAY_APPLIED: 'Relay turn applied',
  RELAY_TURN_APPLIED: 'Relay turn applied',
  RELAY_ONLY_STORE_NOT_RELAYED: 'Relay-only store not on a relay',
  DIST_MAIL_WITH_FROZEN: 'Store mail or Distributor with Frozen',
  STORE_PAIR_APART: 'Stores kept apart',
  STORE_PAIR_TOGETHER: 'Stores that ride together',
  STORE_PAIR_RULE_APPLIED: 'Store pair rule applied',
  DIRECT_DOUBLES_REEQUIPPED: 'Re-equipped for an area driver',
  JURISDICTION_PERMIT_REQUIRED: 'State permit check',
  ROAD_RESTRICTION_NOTE: 'Road restriction',
  NO_SOLUTION: 'No feasible solution',
  UNCERTIFIED_TRUCK_EDGE: 'Truck edge not certified',
  YARD_EQUIPMENT_INSUFFICIENT: 'Yard equipment shortfall',
  MULTI_TEMP_TRAILERS_EXCEEDED: 'Multi-temp trailer shortfall',
  OUTSIDE_RECEIVING_HOURS: 'Outside receiving hours',
  DELIVERY_CURFEW: 'Delivery curfew',
  NIGHT_FROZEN_ONLY_ROUTE: 'Frozen-only route at night',
  RELAY_POLICY_REPLAN_REQUIRED: 'Updated relay policy requires replanning',
  DISTANCE_EVIDENCE_REPLAN_REQUIRED: 'Updated distance evidence requires replanning',
  DIRECT_DOUBLES_DRIVER_UNAVAILABLE: 'Direct-doubles driver availability required',
  DIRECT_DOUBLES_SIMULATED: 'Direct-doubles availability is simulated',
  DIRECT_DOUBLES_REPLAN_REQUIRED: 'Direct-doubles load requires replanning',
  STORE_GROUPS_OVERRIDE_CONFIRMATION_REQUIRED: 'Customer relay eligibility confirmation required',
  RELAY_DELIVERY_WINDOW_EXCEEDED: 'Relay delivery-window conflict',
  MIXED_DELIVERY_DATES: 'More than one delivery day',
  PLAN_FREIGHT_RECONCILIATION_FAILED: 'Plan does not match the order board',
  PLAN_REFERENCE_INTEGRITY_FAILED: 'Broken line-haul pairing',
  UNROUTABLE_INPUT_DESTINATION: 'Destination not in location table',
  UNROUTED_FREIGHT: 'Freight left off the plan',
  STORE_SPLIT_ACROSS_ROUTES: 'Store split across routes',
  TRAILER_STORE_SPLIT: 'Store on both trailers of a set',
  TRAILER_WEIGHT_BALANCE: 'Lead and pup not balanced',
  TRAILER_LOAD_UNPLANNED: 'Lead and pup loads need allocating',
  PUP_DROP_SET: 'Set of 40s with the pup dropped first',
  HIGHLINE_THREE_DAY_PATTERN: 'Highline three-day pattern',
  HIGHLINE_MIXED_ORDER: 'Non-Highline store after a Highline store',
  FROZEN_NOSE_RETURN_STOPS: 'Frozen return stops (nose rule)',
  FROZEN_NOSE_STOP_LIMIT: 'Frozen return stops over the stop limit',
  FROZEN_BULKHEAD_PALLETS: 'Too many Frozen pallets for a bulkhead',
  FROZEN_NOT_LAST: 'Frozen store not the last stop',
  FROZEN_SECOND_STORE: 'Second Frozen store on a trailer',
  DEPARTURE_AFTER_LATEST: 'Leaves after the latest departure',
};

// Mirrors NON_ACKNOWLEDGEABLE_CODES in backend/src/solver/routing_contract.py,
// which refuses these with HTTP 422; a backend test keeps the two in step.
const NON_ACCEPTABLE_CODES = new Set([
  'RELAY_POLICY_REPLAN_REQUIRED',
  'DISTANCE_EVIDENCE_REPLAN_REQUIRED',
  'DIRECT_DOUBLES_DRIVER_UNAVAILABLE',
  'DIRECT_DOUBLES_SIMULATED',
  'DIRECT_DOUBLES_REPLAN_REQUIRED',
  'STORE_GROUPS_OVERRIDE_CONFIRMATION_REQUIRED',
  'RELAY_ONLY_STORE_NOT_RELAYED',
  'DIST_MAIL_WITH_FROZEN',
  'MIXED_DELIVERY_DATES',
  'PLAN_FREIGHT_RECONCILIATION_FAILED',
  'PLAN_REFERENCE_INTEGRITY_FAILED',
  'UNROUTABLE_INPUT_DESTINATION',
  'UNROUTED_FREIGHT',
]);

export function canAcceptFinding(item: ExceptionItem): boolean {
  return item.severity === 'VIOLATION' && !NON_ACCEPTABLE_CODES.has(item.code);
}

export function exceptionLabel(code: string): string {
  return EXCEPTION_LABELS[code] ?? code.replaceAll('_', ' ').toLowerCase();
}

export function exceptionMessage(item: ExceptionItem): string {
  const routePrefix = item.route_id ? `${item.route_id} ` : '';
  return routePrefix && item.message.startsWith(routePrefix)
    ? item.message.slice(routePrefix.length)
    : item.message;
}