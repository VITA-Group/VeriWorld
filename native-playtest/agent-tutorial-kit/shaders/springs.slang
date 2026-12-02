// Distances in centimeters, time in seconds. Each CUDA lane owns one 1 kg ball.
// The spring only pushes while compressed. Gravity acts in contact and flight.
[shader("compute")]
[numthreads(32,1,1)]
void SpringFlight(uint3 tid : SV_DispatchThreadID, uniform RWStructuredBuffer<float> springs)
{
    if (tid.x >= 3) return;
    int offset = 4 + 8 * int(tid.x);
    float h = springs[offset];
    float v = springs[offset + 1];
    float peak = springs[offset + 2];
    float stiffness = springs[offset + 3];
    float active = springs[offset + 4];
    float airborne = springs[offset + 5];
    float peakStep = springs[offset + 7];
    float dt = 1.0 / 120.0;
    int iterations = int(springs[0]);
    for (int j = 0; j < iterations; j++) {
        if (active < 0.5) break;
        float compression = max(64.0 - h, 0.0);
        v += (stiffness * compression - 980.0) * dt;
        h += v * dt;
        if (h > peak) {
            peak = h;
            peakStep = springs[1] + float(j + 1);
        }
        if (h >= 64.0) airborne = 1.0;
        if (airborne > 0.5 && h <= 64.0 && v <= 0.0) {
            // Catch the ball on its first return to the platform.
            h = 64.0; v = 0.0; active = 0.0;
        }
    }
    springs[offset] = h;
    springs[offset + 1] = v;
    springs[offset + 2] = peak;
    springs[offset + 4] = active;
    springs[offset + 5] = airborne;
    springs[offset + 6] = max(64.0 - h, 0.0);
    springs[offset + 7] = peakStep;
}
