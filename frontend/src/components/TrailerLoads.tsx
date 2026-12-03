import type { TrailerLoad } from '../types';

interface Props {
  loads: TrailerLoad[];
  trailerConfig: string;
}

const lb = (value: number) => value.toLocaleString(undefined, { maximumFractionDigits: 0 });

/** Lead and pup of a set, each under its own route number. */
export default function TrailerLoads({ loads, trailerConfig }: Props) {
  const relay = loads.some((load) => load.source === 'relay_tour');
  const onTheWay = Array.from(new Set(
    loads.flatMap((load) => load.stops.filter((stop) => stop.en_route).map((stop) => stop.location_code)),
  ));
  return (
    <div className="drawer-section trailer-loads" data-demo="trailer-loads">
      <h4>
        Trailers{' '}
        <span className="drawer-hint">
          {trailerConfig} · one route and one driver; WMS takes each trailer under its own number
        </span>
      </h4>
      <div className="trailer-loads-grid">
        {loads.map((load) => {
          const name = load.position === 'lead' ? 'Lead' : 'Pup';
          return (
            <section
              key={load.position}
              className={`trailer-load trailer-load--${load.position}`}
              aria-label={`${name} trailer${load.route_number ? ` ${load.route_number}` : ''}`}
            >
              <div className="trailer-load-head">
                <strong>{name} {load.trailer_config}</strong>
                {load.route_number && <span className="trailer-load-number">Route {load.route_number}</span>}
              </div>
              <p className="trailer-load-totals">
                {lb(load.weight_lbs)} of {lb(load.weight_limit_lbs)} lb · {lb(load.cube)} of {lb(load.cube_capacity)} ft³
              </p>
              <ul className="trailer-load-stores">
                {load.stops.map((stop) => (
                  <li key={stop.location_code}>
                    <span className="trailer-load-store">{stop.location_code}</span>
                    <span className="trailer-load-store-name">{stop.location_name}</span>
                    {stop.split && <span className="trailer-load-split" title="This store's freight rides on both trailers">Both trailers</span>}
                    {stop.en_route && <span className="trailer-load-split" title="Delivered on the way, once with both trailers, not on this trailer's tour">On the way</span>}
                    <span className="trailer-load-store-cube">{lb(stop.cube)} ft³</span>
                    {stop.split && (
                      <span className="trailer-load-lines">
                        {stop.lines.map((line) => (
                          line.share < 0.9999
                            ? `${line.cases} cases of ${line.commodity_raw || line.commodity_group}`
                            : line.commodity_raw || line.commodity_group
                        )).join(', ')}
                      </span>
                    )}
                  </li>
                ))}
                {load.stops.length === 0 && <li className="trailer-load-empty">No freight</li>}
              </ul>
            </section>
          );
        })}
      </div>
      <p className="trailer-load-note">
        {relay
          ? `The Sundries driver delivers each trailer on its own tour, so a store on both trailers gets two deliveries${
            onTheWay.length
              ? `, except ${onTheWay.length === 1 ? 'store' : 'stores'} ${onTheWay.join(', ')}, delivered once with both trailers on the way`
              : ''
          }.`
          : 'Stores sit on either trailer only while the lead stays the heavier trailer through every delivery.'}
        {' '}Acme&apos; weight limits: the lead carries at most 34,000 lb on a 40/40,
        40,000 on a 45/45 and 41,000 on a 48/40, 48/28 or 53/28, and the pup takes the rest, never
        more than the lead; sets of 40s and 45s are balanced as evenly as possible. Other sets use
        each trailer&apos;s share of the set&apos;s limit until Acme confirms them.
      </p>
    </div>
  );
}
