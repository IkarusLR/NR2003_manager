#include <windows.h>
#include <stdio.h>
#include <string.h>
#include "papytelemapp.h"

using namespace PapyTelem;

// Adicione no topo, logo após using namespace PapyTelem;
struct DriverMeta {
    bool valid;
    char carNum[8];
    char name[64];
    double lastCrossAt;
    int lastLapNum;
    double bestLap;
};

static DriverMeta drivers[kMaxCars];

static void ResetLapData() {
    for (int i = 0; i < kMaxCars; i++) {
        drivers[i].lastCrossAt = -1.0;
        drivers[i].lastLapNum = -1;
        drivers[i].bestLap = -1.0;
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
        kLapCrossing
    };
    AppRequestDataItems(5, items);
    ResetLapData();

    // Avisa o app_2.py que a memória compartilhada já está pronta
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
                    ResetLapData();
                    if (lastSessionNum >= 0 && lastSessionType > 0) {
                        fprintf(stdout,
                            "{\"type\":\"session\",\"track\":\"%s\",\"session_type\":\"%s\",\"session_num\":%d,\"session_cookie\":%d,\"real_seconds\":%.1f,\"sim_seconds\":%.1f}\n",
                            currentTrack, SessionTypeName(lastSessionType), lastSessionNum, lastSessionCookie, realAccumSec, lastSimTime);
                        fflush(stdout);
                    }
                    lastSessionNum = si->sessionNum;
                    lastSessionCookie = si->sessionCookie;
                    lastSessionType = si->sessionType;
                    realAccumSec = 0.0;
                }
                lastSimTime = si->currentTime;
                // Atualiza em tempo real para o app_2.py não perder a sessão atual se o jogo fechar
                fprintf(stdout,
                    "{\"type\":\"session\",\"track\":\"%s\",\"session_type\":\"%s\",\"session_num\":%d,\"session_cookie\":%d,\"real_seconds\":%.1f,\"sim_seconds\":%.1f}\n",
                    currentTrack, SessionTypeName(lastSessionType), lastSessionNum, lastSessionCookie, realAccumSec, lastSimTime);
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
                    // Evita tempos absurdos (ex.: volta de saída ou reset)
                    if (validLap && lapTime > 5.0 && lapTime < 600.0) {
                        if (d.bestLap < 0.0 || lapTime < d.bestLap) {
                            d.bestLap = lapTime;
                            fprintf(stdout,
                                "{\"type\":\"best_lap\",\"track\":\"%s\",\"session_type\":\"%s\",\"session_num\":%d,\"session_cookie\":%d,\"car_idx\":%d,\"car_num\":\"%s\",\"driver\":\"%s\",\"best_lap\":%.3f}\n",
                                currentTrack, SessionTypeName(lastSessionType), lastSessionNum, lastSessionCookie,
                                lc->carIdx, d.carNum, d.name, d.bestLap);
                            fflush(stdout);
                        }
                    }
                }
                d.lastCrossAt = lc->crossedAt;
                d.lastLapNum = lc->lapNum;
            }
        }
    }
    AppEnd();
    return 0;
}