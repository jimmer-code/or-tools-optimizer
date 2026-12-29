const packing = {
  containers: [
    { id: "Carton L", length: 60, width: 40, height: 36, max_weight: 24, cost: 4.8, max_count: 1 },
  ],
  require_support: true,
  items: [
    { sku: "Coffee kit", length: 30, width: 20, height: 16, weight: 2.8, quantity: 3, upright_only: true },
    { sku: "Grinder", length: 20, width: 20, height: 18, weight: 2.4, quantity: 2, upright_only: true },
    { sku: "Filter pack", length: 20, width: 10, height: 12, weight: 0.6, quantity: 3, upright_only: true },
    { sku: "Glass cup", length: 15, width: 20, height: 14, weight: 0.8, quantity: 2, fragile: true, upright_only: true },
  ],
};

const procurement = {
  demands: [
    { sku: "Headset", quantity: 4 },
    { sku: "Adapter", quantity: 8 },
    { sku: "Hub", quantity: 3 },
  ],
  suppliers: [
    { id: "Pacific", lead_time_days: 5, fixed_shipping_cost: 15, free_shipping_threshold: 125,
      offers: [
        { sku: "Headset", unit_price: 42, moq: 2, max_qty: 3 },
        { sku: "Hub", unit_price: 62, moq: 1 },
      ] },
    { id: "Meridian", lead_time_days: 4, fixed_shipping_cost: 8,
      offers: [
        { sku: "Adapter", unit_price: 9, moq: 4 },
        { sku: "Headset", unit_price: 48, moq: 1 },
      ] },
    { id: "Northstar", lead_time_days: 6, fixed_shipping_cost: 12,
      offers: [
        { sku: "Adapter", unit_price: 14, moq: 2 },
        { sku: "Hub", unit_price: 54, moq: 2 },
      ] },
  ],
  max_lead_time_days: 7,
  customs_parcel_cap_usd: 50,
  parcel_shipping_cost: 8,
  over_cap_duty_rate: 0.35,
};

const roster = {
  employees: [
    ["Alex", ["Lead", "Nurse"], 47], ["Bea", ["Nurse"], 36],
    ["Chris", ["Lead", "Nurse"], 46], ["Dan", ["Nurse"], 38],
    ["Ella", ["Lead", "Nurse"], 44], ["Finn", ["Nurse"], 35],
    ["Gia", ["Nurse"], 37], ["Hugo", ["Lead", "Nurse"], 45],
    ["Iris", ["Nurse"], 36], ["Jin", ["Nurse"], 38],
  ].map(([id, skills, hourly_rate]) => ({ id, skills, max_shifts: 3, hourly_rate })),
  shifts: [0, 1, 2].flatMap(day => [["AM", 6, 14], ["PM", 14, 22], ["Night", 22, 6]]
    .map(([period, start_hour, end_hour]) => ({
      id: `D${day + 1} ${period}`, day, start_hour, end_hour, required_skills: { Lead: 1, Nurse: 2 },
    }))),
  min_rest_hours: 11,
  optimize_for: "fairness",
  time_limit_seconds: 0.65,
};

const routing = {
  depot: { id: "SoMa", lat: 37.776, lon: -122.411, time_window: [480, 1020] },
  stops: [
    ["Mission", 37.759, -122.416, 3], ["Castro", 37.761, -122.435, 4],
    ["Noe Valley", 37.75, -122.433, 2], ["Potrero", 37.757, -122.4, 2],
    ["Japantown", 37.785, -122.43, 3], ["Presidio", 37.797, -122.459, 2],
    ["Marina", 37.8, -122.438, 4], ["Richmond", 37.781, -122.468, 2],
    ["North Beach", 37.804, -122.41, 3], ["Chinatown", 37.794, -122.407, 3],
    ["Embarcadero", 37.795, -122.394, 2], ["South Beach", 37.782, -122.389, 2],
  ].map(([id, lat, lon, demand], i) => ({
    id, lat, lon, demand, service_minutes: 10, time_window: [490 + 10 * (i % 4), 640 + 15 * (i % 3)],
  })),
  vehicles: ["Van 01", "Van 02", "Van 03"].map(id => ({ id, capacity: 12, max_distance_km: 35 })),
  time_limit_seconds: 0.5,
};

export const presets = {
  bin_packing_3d: ["E-commerce carton", packing],
  po_split: ["Cross-border electronics", procurement],
  shift_roster: ["24-hour nursing roster", roster],
  vrp: ["San Francisco deliveries", routing],
};
