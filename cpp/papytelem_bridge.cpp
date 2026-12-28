#include <windows.h>
#include <stdio.h>
#include <string.h>
#include "papytelemapp.h"

using namespace PapyTelem;

struct DriverMeta {
    bool valid;
    char carNum[8];
    char name[64];
    double lastCrossAt;
    int lastLapNum;
    double bestLap;
};

static DriverMeta drivers[kMaxCars];
static int startPosByCarIdx[kMaxCars];
static bool startGridCaptured = false;

static void ResetSessionData() {
    for (int i = 0; i < kMaxCars; i++) {
        drivers[i].lastCrossAt = -1.0;
        drivers[i].lastLapNum = -1;
        drivers[i].bestLap = -1.0;
        startPosByCarIdx[i] = 0;
    }
    startGridCaptured = false;
}

static void PrintJsonEscaped(const char* s) {
    if (!s) return;
    for (const unsigned char* p = (const unsigned char*)s; *p; ++p) {
        if (*p == '\\') {
            fputs("\\\\", stdout);
        } else if (*p == '"') {
            fputs("\\\"", stdout);
        } else if (*p >= 32) {
            fputc(*p, stdout);
        }
    }
}

static const char* SessionTypeName(int t) {
    switch (t) {
        case kSessionTypeTesting:     return "Testing";
        case kSessionTypePractice:    return "Practice";
        case kSessionTypeQualifyLone:
        case kSessionTypeQualifyOpen: return "Qualifying";
        case kSessionTypeRace:        return "Race";
        default:                      return "Unknown";
    }
}

static const char* ReasonOutName(int r) {
    switch (r) {
        case kReasonOutNotOut:             return "Running";
        case kReasonOutBrakeFailure:       return "Brake Failure";
        case kReasonOutCoolantLeak:        return "Coolant Leak";
        case kReasonOutRadiatorLeak:       return "Radiator Leak";
        case kReasonOutEngineFailure:      return "Engine Failure";
        case kReasonOutEngineHeader:       return "Header";
        case kReasonOutEngineValve:        return "Valve";
        case kReasonOutEnginePiston:       return "Piston";
        case kReasonOutEngineGearbox:      return "Gearbox";
        case kReasonOutEngineClutch:       return "Clutch";
        case kReasonOutEngineCamShaft:     return "Camshaft";
        case kReasonOutEngineIgnition:     return "Ignition";
        case kReasonOutEngineFire:         return "Fire";
        case kReasonOutEngineElectrical:   return "Electrical";
        case kReasonOutFuelLeak:           return "Fuel Leak";
        case kReasonOutFuelInjector:       return "Fuel Injector";
        case kReasonOutFuelPump:           return "Fuel Pump";
        case kReasonOutFuelLine:           return "Fuel Line";
        case kReasonOutOilLeak:            return "Oil Leak";
        case kReasonOutOilLine:            return "Oil Line";
        case kReasonOutOilPump:            return "Oil Pump";
        case kReasonOutOilPressure:        return "Oil Pressure";
        case kReasonOutSuspensionFailure:  return "Suspension";
        case kReasonOutTirePuncture:       return "Tire Puncture";
        case kReasonOutTireProblem:        return "Tire Problem";
        case kReasonOutWheelProblem:       return "Wheel Problem";
        case kReasonOutAccident:           return "Accident";
        case kReasonOutRetired:            return "Retired";
        case kReasonOutDisqualified:       return "Disqualified";
        case kReasonOutNoFuel:             return "Out of Fuel";
        case kReasonOutBrakeLine:          return "Brake Line";
        case kReasonOutLostConnection:     return "Lost Connection";
        case kReasonOutEjected:            return "Ejected";
        default:                           return "Retired";
    }
}

static void EmitStandings(
    const Standings* st,
    const char* track,
    int sessionType,
    int sessionNum,
    int sessionCookie
) {
    if (!st) return;

    bool isOfficial = (st->flags & kStandingsOfficial) != 0;
    bool isRace = (st->flags & kStandingsForRace) != 0;

    // Na primeira leitura válida da corrida, grava a ordem de largada
    if (isRace && !startGridCaptured) {
        int validCount = 0;
        for (int i = 0; i < kMaxCars; i++) {
            int cIdx = st->position[i].carIdx;
            if (cIdx == kCarIdxInvalid) break;
            if (cIdx >= 0 && cIdx < kMaxCars && drivers[cIdx].valid) {
                startPosByCarIdx[cIdx] = i + 1;
                validCount++;
            }
        }
        if (validCount > 0) startGridCaptured = true;
    }

    fputs("{\"type\":\"standings\",\"track\":\"", stdout);
    PrintJsonEscaped(track);
    fprintf(stdout,
        "\",\"session_type\":\"%s\",\"session_num\":%d,\"session_cookie\":%d"
        ",\"official\":%s,\"is_race\":%s"
        ",\"laps_complete\":%d,\"average_lap\":%.3f"
        ",\"cautions\":%d,\"caution_laps\":%d,\"lead_changes\":%d",
        SessionTypeName(sessionType),
        sessionNum,
        sessionCookie,
        isOfficial ? "true" : "false",
        isRace ? "true" : "false",
        st->lapsComplete,
        st->averageLapTime,
        st->numCautionFlags,
        st->numCautionLaps,
        st->numLeadChanges
    );

    // Volta mais rápida oficial da sessão (quando disponível)
    if (st->fastestLap.carIdx != kCarIdxInvalid && st->fastestLap.carIdx >= 0 && st->fastestLap.carIdx < kMaxCars) {
        const DriverMeta& fd = drivers[st->fastestLap.carIdx];
        fputs(",\"fastest_lap\":{\"car_num\":\"", stdout);
        PrintJsonEscaped(fd.carNum);
        fputs("\",\"driver\":\"", stdout);
        PrintJsonEscaped(fd.name);
        fprintf(stdout, "\",\"time\":%.3f,\"lap\":%d}", st->fastestLap.time, st->fastestLap.lap);
    }

    fputs(",\"entries\":[", stdout);
    bool first = true;
    for (int i = 0; i < kMaxCars; i++) {
        const StandingsEntry& e = st->position[i];
        if (e.carIdx == kCarIdxInvalid) break;
        if (e.carIdx < 0 || e.carIdx >= kMaxCars) continue;
        if (!drivers[e.carIdx].valid) continue;

        const DriverMeta& d = drivers[e.carIdx];
        if (!first) fputc(',', stdout);
        first = false;

        fprintf(stdout, "{\"pos\":%d,\"start_pos\":%d,\"car_idx\":%d,\"car_num\":\"",
            i + 1,
            startPosByCarIdx[e.carIdx],
            e.carIdx
        );
        PrintJsonEscaped(d.carNum);
        fputs("\",\"driver\":\"", stdout);
        PrintJsonEscaped(d.name);
        fprintf(stdout,
            "\",\"time\":%.3f,\"lap\":%d,\"laps_led\":%d,\"status\":\"%s\",\"incidents\":%d}",
            e.time,
            e.lap,
            e.lapsLead,
            ReasonOutName(e.reasonOut),
            e.incidents
        );
    }
    fputs("]}\n", stdout);
    fflush(stdout);
}

int main() {
    if (!AppBegin("NR2003")) {
        fprintf(stdout, "{\"type\":\"error\",\"msg\":\"AppBegin failed\"}\n");
        fflush(stdout);
        return 1;
    }

    eSimDataType items[] = {
        kCurrentWeekend,
        kSessionInfo,
        kGameIsPaused,
        kDriverEntry,
        kLapCrossing,
        kStandings
    };
    AppRequestDataItems(6, items);
    ResetSessionData();

    // Avisa o app.py que a memória compartilhada já está pronta
    fprintf(stdout, "{\"type\":\"ready\"}\n");
    fflush(stdout);

    char currentTrack[64] = "";
    int lastSessionNum = -1;
    int lastSessionCookie = -1;
    int lastSessionType = 0;
    bool paused = false;
    double realAccumSec = 0.0;
    float lastSimTime = 0.0f;
    DWORD lastTick = GetTickCount();
    DWORD lastStandingsEmit = 0;

    while (true) {
        eSimDataType stateType = kNoStateInfo;
        AppWaitForNewSample(&stateType, 250);

        DWORD now = GetTickCount();
        double dt = (now - lastTick) / 1000.0;
        lastTick = now;

        if (!paused && lastSessionNum >= 0 && lastSessionType > 0) {
            realAccumSec += dt;
        }

        if (stateType == kGameIsPaused) {
            const GameIsPaused* gp = (const GameIsPaused*)AppGetSimData(kGameIsPaused);
            if (gp) paused = gp->paused;
        } else if (stateType == kCurrentWeekend) {
            const CurrentWeekend* cw = (const CurrentWeekend*)AppGetSimData(kCurrentWeekend);
            if (cw) {
                strncpy(currentTrack, cw->track, sizeof(currentTrack) - 1);
                currentTrack[sizeof(currentTrack) - 1] = '\0';
            }
        } else if (stateType == kSessionInfo) {
            const SessionInfo* si = (const SessionInfo*)AppGetSimData(kSessionInfo);
            if (si) {
                if (si->sessionNum != lastSessionNum || si->sessionCookie != lastSessionCookie) {
                    ResetSessionData();
                    if (lastSessionNum >= 0 && lastSessionType > 0) {
                        fputs("{\"type\":\"session\",\"track\":\"", stdout);
                        PrintJsonEscaped(currentTrack);
                        fprintf(stdout,
                            "\",\"session_type\":\"%s\",\"session_num\":%d,\"session_cookie\":%d,\"real_seconds\":%.1f,\"sim_seconds\":%.1f}\n",
                            SessionTypeName(lastSessionType), lastSessionNum, lastSessionCookie, realAccumSec, lastSimTime);
                        fflush(stdout);
                    }
                    lastSessionNum = si->sessionNum;
                    lastSessionCookie = si->sessionCookie;
                    lastSessionType = si->sessionType;
                    realAccumSec = 0.0;
                    lastStandingsEmit = 0;
                }
                lastSimTime = si->currentTime;
                fputs("{\"type\":\"session\",\"track\":\"", stdout);
                PrintJsonEscaped(currentTrack);
                fprintf(stdout,
                    "\",\"session_type\":\"%s\",\"session_num\":%d,\"session_cookie\":%d,\"real_seconds\":%.1f,\"sim_seconds\":%.1f}\n",
                    SessionTypeName(lastSessionType), lastSessionNum, lastSessionCookie, realAccumSec, lastSimTime);
                fflush(stdout);
            }
        } else if (stateType == kDriverEntry) {
            const DriverEntry* de = (const DriverEntry*)AppGetSimData(kDriverEntry);
            if (de && de->carIdx >= 0 && de->carIdx < kMaxCars) {
                if (de->flags & kDriverIsPaceCar) {
                    drivers[de->carIdx].valid = false;
                } else {
                    drivers[de->carIdx].valid = true;
                    strncpy(drivers[de->carIdx].carNum, de->carNum, 3);
                    drivers[de->carIdx].carNum[3] = '\0';
                    strncpy(drivers[de->carIdx].name, de->name, 63);
                    drivers[de->carIdx].name[63] = '\0';
                }
            }
        } else if (stateType == kLapCrossing) {
            const LapCrossing* lc = (const LapCrossing*)AppGetSimData(kLapCrossing);
            if (lc && lc->carIdx >= 0 && lc->carIdx < kMaxCars && drivers[lc->carIdx].valid) {
                DriverMeta& d = drivers[lc->carIdx];
                bool validLap = !(lc->flags & kCrossTimeInvalid);

                if (d.lastCrossAt >= 0.0 && lc->lapNum == d.lastLapNum + 1) {
                    double lapTime = lc->crossedAt - d.lastCrossAt;
                    if (validLap && lapTime > 5.0 && lapTime < 600.0) {
                        if (d.bestLap < 0.0 || lapTime < d.bestLap) {
                            d.bestLap = lapTime;
                            fputs("{\"type\":\"best_lap\",\"track\":\"", stdout);
                            PrintJsonEscaped(currentTrack);
                            fprintf(stdout,
                                "\",\"session_type\":\"%s\",\"session_num\":%d,\"session_cookie\":%d,\"car_idx\":%d,\"car_num\":\"",
                                SessionTypeName(lastSessionType), lastSessionNum, lastSessionCookie, lc->carIdx);
                            PrintJsonEscaped(d.carNum);
                            fputs("\",\"driver\":\"", stdout);
                            PrintJsonEscaped(d.name);
                            fprintf(stdout, "\",\"best_lap\":%.3f}\n", d.bestLap);
                            fflush(stdout);
                        }
                    }
                }
                d.lastCrossAt = lc->crossedAt;
                d.lastLapNum = lc->lapNum;
            }
        } else if (stateType == kStandings) {
            const Standings* st = (const Standings*)AppGetSimData(kStandings);
            if (st) {
                bool isOfficial = (st->flags & kStandingsOfficial) != 0;
                if (isOfficial || (now - lastStandingsEmit) >= 2000) {
                    EmitStandings(st, currentTrack, lastSessionType, lastSessionNum, lastSessionCookie);
                    lastStandingsEmit = now;
                }
            }
        }
    }

    AppEnd();
    return 0;
}