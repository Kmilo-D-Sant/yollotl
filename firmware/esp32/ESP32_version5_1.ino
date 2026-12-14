/*
  Medio Puente / Buck CD-CD para electrocoagulación
  ESP32 DevKit V1

  VERSIÓN YOLLOT - PULSOS IGUALES:
  - Dos pulsos MCPWM iguales, desfasados 180 grados.
  - GPIO25 = salida PWM A.
  - GPIO26 = salida PWM B, mismo duty que A.
  - GPIO27 = relevador principal.
  - GPIO14 = relevador de capacitores.
  - GPIO34 = sensor Hall ADC1.
  - ADC de 12 bits: 0 a 4095.
  - Cero inicial informado: 1930.
  - Corrección de apagado de GPIO33.

  Ambos pulsos crecen juntos con la rampa. Entre A y B quedan
  intervalos con ambas salidas en LOW, nunca un pulso inverso.

  Se conserva el protocolo serial utilizado por Raspberry:
  FREQ
  DEAD
  START
  DUTY
  STOP
  MEASURE
  STATUS
  RELAY ON/OFF
  CAP ON/OFF
  ZERO
  TARE
*/

#include <Arduino.h>
#include "driver/mcpwm_prelude.h"
#include "esp_err.h"

const char *FIRMWARE_VERSION = "PWM_YOLLOT_R4";

// ============================================================
// PINES ESP32
// ============================================================

const int HIN = 25;
const int LIN = 26;

const int RELAY_FUENTE = 27;
const int RELAY_CAPACITORES = 14;

const int HALL_PIN = 34;

// AJ-SR04M: TRIG en GPIO18 y ECHO en GPIO19.
const int LEVEL_TRIG_PIN = 18;
const int LEVEL_ECHO_PIN = 19;
unsigned long ultimaLecturaNivelMs = 0;
volatile uint32_t inicioEcoUs = 0;
volatile uint32_t duracionEcoUs = 0;
volatile bool ecoInicioDetectado = false;
volatile bool ecoListo = false;
bool medicionNivelActiva = false;
unsigned long inicioEsperaEcoMs = 0;

// true  = relevador activo con LOW.
// false = relevador activo con HIGH.
const bool RELAY_FUENTE_ACTIVO_EN_LOW = true;
const bool RELAY_CAP_ACTIVO_EN_LOW = true;

// ============================================================
// ADC ESP32
// ============================================================

const int ADC_MAX = 4095;
const float VREF = 3.3;

// Valor inicial informado.
// calibrarCeroHall() lo sustituye por el cero medido.
int ceroHallADC = 1930;

// ============================================================
// SENSOR HALL
// ============================================================

// Ajustar de acuerdo con el modelo real del sensor
// y con cualquier divisor de voltaje instalado.
//
// ACS758 50 A  = 0.0400 V/A
// ACS758 100 A = 0.0200 V/A
// ACS758 150 A = 0.0133 V/A
// ACS758 200 A = 0.0100 V/A
const float SENSIBILIDAD_V_A = 0.0400;

const float FACTOR_CALIBRACION = 1.0;
const float ZONA_MUERTA_A = 0.18;

// ============================================================
// SEGURIDAD
// ============================================================

const float LIMITE_CORRIENTE_A = 5.0;
// Dos pulsos iguales separados medio periodo nunca pueden llegar a 50 %.
// El límite real se calcula con la frecuencia y el tiempo muerto elegidos.
const float DUTY_MAX_ABSOLUTO = 49.9;

// Tres lecturas consecutivas para disparar protección.
const int EVENTOS_SOBRECORRIENTE_REQUERIDOS = 3;

// Intervalo de revisión de corriente.
const unsigned long INTERVALO_PROTECCION_MS = 20;

// ============================================================
// PWM MCPWM
// ============================================================

const int FREQ_MIN_HZ = 1000;
const int FREQ_MAX_HZ = 20000;

int freqHz = 1000;
float deadtimeUs = 5.0;

float dutyObjetivo = 0.0;
float dutyActual = 0.0;

bool activo = false;
bool mcpwmCreado = false;

bool relayFuenteEncendido = false;
bool relayCapacitoresEncendido = false;

// Rampa de duty.
unsigned long ultimoRampMs = 0;

const unsigned long INTERVALO_RAMP_MS = 20;
const float PASO_RAMP_DUTY = 0.1;

/*
  Resolución MCPWM:

  10 MHz:
  1 tick = 0.1 us
  1 us   = 10 ticks
  5 us   = 50 ticks
*/
const uint32_t MCPWM_RESOLUTION_HZ = 10000000UL;

mcpwm_timer_handle_t pwmTimer = nullptr;
mcpwm_oper_handle_t pwmOperator = nullptr;
mcpwm_cmpr_handle_t pwmComparadorA = nullptr;
mcpwm_cmpr_handle_t pwmComparadorB = nullptr;

mcpwm_gen_handle_t pwmGeneradorA = nullptr;
mcpwm_gen_handle_t pwmGeneradorB = nullptr;

uint32_t pwmPeriodoTicks = 0;
uint32_t pwmMedioPeriodoTicks = 0;

// ============================================================
// SENSOR Y MEDICIÓN
// ============================================================

float corrienteAnterior = 0.0;

bool medicionEnCurso = false;
String modoMedicion = "MANUAL";

const int MUESTRAS_MEDICION = 300;
const unsigned long INTERVALO_MUESTREO_US = 713;

long sumaADC = 0;
int muestrasTomadas = 0;

int adcMinimo = ADC_MAX;
int adcMaximo = 0;

unsigned long ultimoMuestreoUs = 0;

// ============================================================
// PROTECCIÓN
// ============================================================

unsigned long ultimoChequeoProteccionMs = 0;
int contadorSobrecorriente = 0;

// ============================================================
// DECLARACIONES
// ============================================================

void setRelayFuente(bool encender);
void setRelayCapacitores(bool encender);

bool verificarEspError(
  esp_err_t resultado,
  const char *operacion
);

void forzarSalidasPWMBajas();

float calcularDutyMaximoPermitido();

void destruirPWMHardware();

void configurarPWMHardware(
  int nuevaFreq,
  float nuevoDeadUs,
  float duty
);

void aplicarDutySinReiniciarTimer(float duty);

void habilitarPWMHardware();
void deshabilitarPWMHardware();

void iniciarPWM(float nuevoDuty);
void apagarPWM();
void actualizarRampDuty();

void calibrarCeroHall();

float convertirADCaVoltaje(float adc);
float convertirADCaCorriente(float adc);
float leerCorrienteInstantanea();

void proteccionRapidaCorriente();

void iniciarMedicion(String modo);
void procesarMedicionManual();
void enviarResultadoMedicion();

void leerSerial();
void imprimirStatus();

// ============================================================
// CONTROL DE ERRORES MCPWM
// ============================================================

bool verificarEspError(
  esp_err_t resultado,
  const char *operacion
) {
  if (resultado == ESP_OK) {
    return true;
  }

  Serial.print("ERROR MCPWM ");
  Serial.print(operacion);
  Serial.print(": ");
  Serial.println(
    esp_err_to_name(resultado)
  );

  activo = false;
  return false;
}

// ============================================================
// APAGADO FÍSICO SEGURO DEL PWM
// ============================================================

void forzarSalidasPWMBajas() {
  /*
    Ninguna salida está invertida: force 0 lleva GPIO25 y GPIO26
    físicamente a LOW.
  */

  if (pwmGeneradorA != nullptr) {
    esp_err_t resultadoA =
      mcpwm_generator_set_force_level(
        pwmGeneradorA,
        0,
        true
      );

    if (resultadoA != ESP_OK) {
      Serial.print(
        "ERROR forzando GPIO25 LOW: "
      );

      Serial.println(
        esp_err_to_name(resultadoA)
      );
    }
  }

  if (pwmGeneradorB != nullptr) {
    esp_err_t resultadoB =
      mcpwm_generator_set_force_level(
        pwmGeneradorB,
        0,
        true
      );

    if (resultadoB != ESP_OK) {
      Serial.print(
        "ERROR forzando GPIO26 LOW: "
      );

      Serial.println(
        esp_err_to_name(resultadoB)
      );
    }
  }

  activo = false;
}

float calcularDutyMaximoPermitido() {
  const float periodoUs =
    1000000.0 / float(freqHz);

  float maximo =
    50.0 -
    (100.0 * deadtimeUs / periodoUs);

  if (maximo > DUTY_MAX_ABSOLUTO) {
    maximo = DUTY_MAX_ABSOLUTO;
  }

  if (maximo < 0.1) {
    maximo = 0.1;
  }

  return maximo;
}

// ============================================================
// SETUP
// ============================================================

void IRAM_ATTR capturarEcoNivel() {
  const uint32_t ahoraUs = micros();
  if (digitalRead(LEVEL_ECHO_PIN) == HIGH) {
    inicioEcoUs = ahoraUs;
    ecoInicioDetectado = true;
  } else if (ecoInicioDetectado) {
    duracionEcoUs = ahoraUs - inicioEcoUs;
    ecoListo = true;
    ecoInicioDetectado = false;
  }
}

void setup() {
  pinMode(HIN, OUTPUT);
  pinMode(LIN, OUTPUT);

  pinMode(RELAY_FUENTE, OUTPUT);
  pinMode(RELAY_CAPACITORES, OUTPUT);

  pinMode(HALL_PIN, INPUT);
  pinMode(LEVEL_TRIG_PIN, OUTPUT);
  pinMode(LEVEL_ECHO_PIN, INPUT);
  digitalWrite(LEVEL_TRIG_PIN, LOW);
  attachInterrupt(
    digitalPinToInterrupt(LEVEL_ECHO_PIN),
    capturarEcoNivel,
    CHANGE
  );

  // ADC ESP32 a 12 bits: 0 a 4095.
  analogReadResolution(12);

  // Atenuación para utilizar un rango amplio del ADC.
  analogSetPinAttenuation(
    HALL_PIN,
    ADC_11db
  );

  // Estado seguro antes de crear MCPWM.
  digitalWrite(HIN, LOW);
  digitalWrite(LIN, LOW);

  setRelayFuente(false);
  setRelayCapacitores(false);

  Serial.begin(115200);
  Serial.setTimeout(20);

  delay(1000);

  Serial.println(
    "ESP32 listo - PWM Yollot: pulsos iguales a 180 grados"
  );

  Serial.print("FIRMWARE=");
  Serial.println(FIRMWARE_VERSION);

  Serial.println(
    "GPIO25 = HIN / MCPWM A"
  );

  Serial.println(
    "GPIO26 = PWM B / mismo duty, desfase 180 grados"
  );

  Serial.println(
    "GPIO27 = RELAY FUENTE"
  );

  Serial.println(
    "GPIO14 = RELAY CAPACITORES / PRECARGA"
  );

  Serial.println(
    "GPIO34 = Sensor Hall ADC1"
  );

  Serial.println(
    "ADC ESP32 = 12 bits / 0..4095"
  );

  configurarPWMHardware(
    freqHz,
    deadtimeUs,
    0.0
  );

  apagarPWM();

  Serial.println(
    "Calibrando cero Hall..."
  );

  calibrarCeroHall();

  Serial.print("CERO_ADC ");
  Serial.println(ceroHallADC);

  Serial.print("CERO_V ");
  Serial.println(
    convertirADCaVoltaje(ceroHallADC),
    4
  );

  Serial.println("Comandos:");
  Serial.println("FREQ 1000");
  Serial.println("FREQ 5000");
  Serial.println("FREQ 10000");
  Serial.println("FREQ 20000");
  Serial.println("DEAD 3");
  Serial.println("DEAD 5");
  Serial.println("START 5");
  Serial.println("DUTY 10");
  Serial.println("STOP");
  Serial.println("PINS");
  Serial.println("MEASURE");
  Serial.println("STATUS");
  Serial.println("RELAY ON");
  Serial.println("RELAY OFF");
  Serial.println("CAP ON");
  Serial.println("CAP OFF");
  Serial.println("ZERO");
  Serial.println("TARE");
}

// ============================================================
// LOOP
// ============================================================

void loop() {
  leerSerial();
  actualizarNivelUltrasonico();
  actualizarRampDuty();
  procesarMedicionManual();
  proteccionRapidaCorriente();
}

// ============================================================
// DESTRUIR MCPWM
// ============================================================

void destruirPWMHardware() {
  activo = false;

  /*
    Antes de detener y eliminar MCPWM,
    llevar físicamente ambas salidas a LOW.
  */
  forzarSalidasPWMBajas();

  delayMicroseconds(10);

  if (pwmTimer != nullptr) {
    mcpwm_timer_start_stop(
      pwmTimer,
      MCPWM_TIMER_STOP_EMPTY
    );

    mcpwm_timer_disable(pwmTimer);
  }

  if (pwmGeneradorA != nullptr) {
    mcpwm_del_generator(
      pwmGeneradorA
    );

    pwmGeneradorA = nullptr;
  }

  if (pwmGeneradorB != nullptr) {
    mcpwm_del_generator(
      pwmGeneradorB
    );

    pwmGeneradorB = nullptr;
  }

  if (pwmComparadorA != nullptr) {
    mcpwm_del_comparator(
      pwmComparadorA
    );

    pwmComparadorA = nullptr;
  }

  if (pwmComparadorB != nullptr) {
    mcpwm_del_comparator(
      pwmComparadorB
    );

    pwmComparadorB = nullptr;
  }

  if (pwmOperator != nullptr) {
    mcpwm_del_operator(
      pwmOperator
    );

    pwmOperator = nullptr;
  }

  if (pwmTimer != nullptr) {
    mcpwm_del_timer(
      pwmTimer
    );

    pwmTimer = nullptr;
  }

  mcpwmCreado = false;

  /*
    Después de eliminar MCPWM, devolver los GPIO
    a control digital y mantenerlos en LOW.
  */
  pinMode(HIN, OUTPUT);
  pinMode(LIN, OUTPUT);

  digitalWrite(HIN, LOW);
  digitalWrite(LIN, LOW);
}

// ============================================================
// CONFIGURAR PWM MCPWM
// ============================================================

void configurarPWMHardware(
  int nuevaFreq,
  float nuevoDeadUs,
  float duty
) {
  if (nuevaFreq < FREQ_MIN_HZ) {
    nuevaFreq = FREQ_MIN_HZ;
  }

  if (nuevaFreq > FREQ_MAX_HZ) {
    nuevaFreq = FREQ_MAX_HZ;
  }

  if (nuevoDeadUs < 3.0) {
    nuevoDeadUs = 3.0;
  }

  if (nuevoDeadUs > 5.0) {
    nuevoDeadUs = 5.0;
  }

  if (duty < 0.0) {
    duty = 0.0;
  }

  bool estabaActivo = activo;

  destruirPWMHardware();

  freqHz = nuevaFreq;
  deadtimeUs = nuevoDeadUs;

  const float dutyMaximo =
    calcularDutyMaximoPermitido();

  if (duty > dutyMaximo) {
    duty = dutyMaximo;
  }

  // La API de ESP-IDF recibe el periodo completo. En modo UP_DOWN,
  // el controlador divide internamente este valor para obtener el pico.
  pwmPeriodoTicks =
    MCPWM_RESOLUTION_HZ /
    uint32_t(freqHz);

  if (pwmPeriodoTicks < 20) {
    pwmPeriodoTicks = 20;
  }

  pwmMedioPeriodoTicks =
    pwmPeriodoTicks / 2UL;

  // ----------------------------------------------------------
  // TIMER
  // ----------------------------------------------------------

  mcpwm_timer_config_t timerConfig = {};

  timerConfig.group_id = 0;

  timerConfig.clk_src =
    MCPWM_TIMER_CLK_SRC_DEFAULT;

  timerConfig.resolution_hz =
    MCPWM_RESOLUTION_HZ;

  timerConfig.period_ticks =
    pwmPeriodoTicks;

  timerConfig.count_mode =
    MCPWM_TIMER_COUNT_MODE_UP_DOWN;

  if (
    !verificarEspError(
      mcpwm_new_timer(
        &timerConfig,
        &pwmTimer
      ),
      "crear timer"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  // ----------------------------------------------------------
  // OPERADOR
  // ----------------------------------------------------------

  mcpwm_operator_config_t operatorConfig = {};

  operatorConfig.group_id = 0;

  if (
    !verificarEspError(
      mcpwm_new_operator(
        &operatorConfig,
        &pwmOperator
      ),
      "crear operador"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  if (
    !verificarEspError(
      mcpwm_operator_connect_timer(
        pwmOperator,
        pwmTimer
      ),
      "conectar operador"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  // ----------------------------------------------------------
  // COMPARADORES: fin del pulso A y fin del pulso B.
  // ----------------------------------------------------------

  mcpwm_comparator_config_t comparatorConfig = {};

  comparatorConfig.flags.update_cmp_on_tez =
    true;

  if (
    !verificarEspError(
      mcpwm_new_comparator(
        pwmOperator,
        &comparatorConfig,
        &pwmComparadorA
      ),
      "crear comparador A"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  if (
    !verificarEspError(
      mcpwm_new_comparator(
        pwmOperator,
        &comparatorConfig,
        &pwmComparadorB
      ),
      "crear comparador B"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  // ----------------------------------------------------------
  // GENERADOR A
  // ----------------------------------------------------------

  mcpwm_generator_config_t generadorAConfig = {};

  generadorAConfig.gen_gpio_num = HIN;

  if (
    !verificarEspError(
      mcpwm_new_generator(
        pwmOperator,
        &generadorAConfig,
        &pwmGeneradorA
      ),
      "crear generador A"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  // ----------------------------------------------------------
  // GENERADOR B
  // ----------------------------------------------------------

  mcpwm_generator_config_t generadorBConfig = {};

  generadorBConfig.gen_gpio_num = LIN;

  if (
    !verificarEspError(
      mcpwm_new_generator(
        pwmOperator,
        &generadorBConfig,
        &pwmGeneradorB
      ),
      "crear generador B"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  // ----------------------------------------------------------
  // ACCIONES DEL GENERADOR A
  // ----------------------------------------------------------

  /*
    A comienza en EMPTY y termina al subir hasta comparador A.
    Permanece LOW durante el resto del ciclo.
  */

  if (
    !verificarEspError(
      mcpwm_generator_set_action_on_timer_event(
        pwmGeneradorA,
        MCPWM_GEN_TIMER_EVENT_ACTION(
          MCPWM_TIMER_DIRECTION_UP,
          MCPWM_TIMER_EVENT_EMPTY,
          MCPWM_GEN_ACTION_HIGH
        )
      ),
      "accion EMPTY A"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  if (
    !verificarEspError(
      mcpwm_generator_set_action_on_compare_event(
        pwmGeneradorA,
        MCPWM_GEN_COMPARE_EVENT_ACTION(
          MCPWM_TIMER_DIRECTION_UP,
          pwmComparadorA,
          MCPWM_GEN_ACTION_LOW
        )
      ),
      "accion COMPARE A"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  // ----------------------------------------------------------
  // ACCIONES DEL GENERADOR B
  // ----------------------------------------------------------

  /*
    B comienza en FULL (medio periodo después de A) y termina
    al bajar hasta comparador B. Tiene exactamente el mismo ancho.
  */
  if (
    !verificarEspError(
      mcpwm_generator_set_action_on_timer_event(
        pwmGeneradorB,
        MCPWM_GEN_TIMER_EVENT_ACTION(
          MCPWM_TIMER_DIRECTION_DOWN,
          MCPWM_TIMER_EVENT_FULL,
          MCPWM_GEN_ACTION_HIGH
        )
      ),
      "accion FULL B"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  if (
    !verificarEspError(
      mcpwm_generator_set_action_on_compare_event(
        pwmGeneradorB,
        MCPWM_GEN_COMPARE_EVENT_ACTION(
          MCPWM_TIMER_DIRECTION_DOWN,
          pwmComparadorB,
          MCPWM_GEN_ACTION_LOW
        )
      ),
      "accion COMPARE B"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  // ----------------------------------------------------------
  // ESTADO SEGURO ANTES DE ARRANCAR TIMER
  // ----------------------------------------------------------

  /*
    A = force 0 -> GPIO25 LOW.
    B = force 0 -> GPIO26 LOW.
  */
  forzarSalidasPWMBajas();

  // Configurar el duty inicial.
  aplicarDutySinReiniciarTimer(duty);

  // Habilitar timer.
  if (
    !verificarEspError(
      mcpwm_timer_enable(pwmTimer),
      "habilitar timer"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  // Arrancar timer.
  if (
    !verificarEspError(
      mcpwm_timer_start_stop(
        pwmTimer,
        MCPWM_TIMER_START_NO_STOP
      ),
      "arrancar timer"
    )
  ) {
    destruirPWMHardware();
    return;
  }

  mcpwmCreado = true;
  activo = false;

  Serial.print("PWM_CONFIG ");

  Serial.print("FREQ=");
  Serial.print(freqHz);

  Serial.print(" DEADUS=");
  Serial.print(deadtimeUs, 1);

  Serial.print(" DUTY=");
  Serial.print(duty, 1);

  Serial.print(" PERIOD_TICKS=");
  Serial.print(pwmPeriodoTicks);

  Serial.print(" COMPARE_TICKS=");
  Serial.print(
    uint32_t(
      pwmPeriodoTicks *
      duty /
      100.0
    )
  );

  Serial.print(" DUTY_MAX=");
  Serial.println(dutyMaximo, 2);

  /*
    Si se cambió frecuencia o deadtime con PWM activo,
    volver a liberar las salidas.
  */
  if (
    estabaActivo &&
    duty > 0.0
  ) {
    habilitarPWMHardware();
  }
}

// ============================================================
// ACTUALIZAR DUTY SIN RECREAR MCPWM
// ============================================================

void aplicarDutySinReiniciarTimer(
  float duty
) {
  if (duty < 0.0) {
    duty = 0.0;
  }

  const float dutyMaximo =
    calcularDutyMaximoPermitido();

  if (duty > dutyMaximo) {
    duty = dutyMaximo;
  }

  if (
    pwmComparadorA == nullptr ||
    pwmComparadorB == nullptr
  ) {
    return;
  }

  // Ancho de cada pulso calculado sobre el ciclo completo.
  uint32_t anchoTicks =
    uint32_t(
      pwmPeriodoTicks *
      duty /
      100.0
    );

  // Los comparadores MCPWM solo aceptan valores menores que period_ticks.
  // En reposo las salidas están forzadas a LOW, pero conservamos valores
  // internos válidos para que el comparador B nunca reciba period_ticks.
  if (anchoTicks < 1) {
    anchoTicks = 1;
  }

  uint32_t deadTicks =
    uint32_t(
      deadtimeUs *
      (MCPWM_RESOLUTION_HZ / 1000000.0)
    );

  uint32_t anchoMaximoTicks =
    pwmMedioPeriodoTicks > deadTicks ?
    pwmMedioPeriodoTicks - deadTicks : 1;

  if (anchoTicks > anchoMaximoTicks) {
    anchoTicks = anchoMaximoTicks;
  }

  verificarEspError(
    mcpwm_comparator_set_compare_value(
      pwmComparadorA,
      anchoTicks
    ),
    "cambiar duty A"
  );

  verificarEspError(
    mcpwm_comparator_set_compare_value(
      pwmComparadorB,
      pwmMedioPeriodoTicks - anchoTicks
    ),
    "cambiar duty B"
  );
}

// ============================================================
// HABILITAR PWM
// ============================================================

void habilitarPWMHardware() {
  if (
    !mcpwmCreado ||
    pwmGeneradorA == nullptr ||
    pwmGeneradorB == nullptr
  ) {
    Serial.println(
      "ERROR: MCPWM no inicializado"
    );

    activo = false;
    return;
  }

  /*
    -1 elimina el nivel forzado.
    Los generadores vuelven a ser controlados
    por el timer, comparador y deadtime.
  */

  if (
    !verificarEspError(
      mcpwm_generator_set_force_level(
        pwmGeneradorA,
        -1,
        true
      ),
      "liberar generador A"
    )
  ) {
    activo = false;
    return;
  }

  if (
    !verificarEspError(
      mcpwm_generator_set_force_level(
        pwmGeneradorB,
        -1,
        true
      ),
      "liberar generador B"
    )
  ) {
    forzarSalidasPWMBajas();
    return;
  }

  activo = true;
}

// ============================================================
// DESHABILITAR PWM
// ============================================================

void deshabilitarPWMHardware() {
  /*
    Esta función es la corrección principal.

    Ambas salidas se fuerzan directamente a cero.
  */

  forzarSalidasPWMBajas();

  activo = false;
}

// ============================================================
// CONTROL DEL PWM
// ============================================================

void iniciarPWM(float nuevoDuty) {
  if (nuevoDuty <= 0.0) {
    apagarPWM();
    return;
  }

  const float dutyMaximo =
    calcularDutyMaximoPermitido();

  if (nuevoDuty > dutyMaximo) {
    nuevoDuty = dutyMaximo;
  }

  if (!mcpwmCreado) {
    configurarPWMHardware(
      freqHz,
      deadtimeUs,
      0.0
    );
  }

  dutyObjetivo = nuevoDuty;
  dutyActual = PASO_RAMP_DUTY;

  if (dutyActual > dutyObjetivo) {
    dutyActual = dutyObjetivo;
  }

  aplicarDutySinReiniciarTimer(
    dutyActual
  );

  habilitarPWMHardware();

  ultimoRampMs = millis();

  contadorSobrecorriente = 0;

  ultimoChequeoProteccionMs =
    millis();

  Serial.print(
    "PWM START HARDWARE DUTY_OBJ="
  );

  Serial.print(
    dutyObjetivo,
    1
  );

  Serial.print(" FREQ=");
  Serial.print(freqHz);

  Serial.print(" DEADUS=");
  Serial.println(
    deadtimeUs,
    1
  );
}

void apagarPWM() {
  /*
    Paro seguro: retirar MCPWM de la matriz GPIO y devolver
    GPIO25/GPIO26 a control digital LOW.
    El próximo START recreará automáticamente el MCPWM.
  */
  destruirPWMHardware();

  dutyActual = 0.0;
  dutyObjetivo = 0.0;

  contadorSobrecorriente = 0;

  Serial.println(
    "STOP: PWM apagado. Relevador sin cambios."
  );
}

void actualizarRampDuty() {
  if (!activo) {
    return;
  }

  unsigned long ahora =
    millis();

  if (
    ahora - ultimoRampMs <
    INTERVALO_RAMP_MS
  ) {
    return;
  }

  ultimoRampMs = ahora;

  if (
    dutyActual <
    dutyObjetivo
  ) {
    dutyActual +=
      PASO_RAMP_DUTY;

    if (
      dutyActual >
      dutyObjetivo
    ) {
      dutyActual =
        dutyObjetivo;
    }

    aplicarDutySinReiniciarTimer(
      dutyActual
    );
  }

  if (
    dutyActual >
    dutyObjetivo
  ) {
    dutyActual -=
      PASO_RAMP_DUTY;

    if (
      dutyActual <
      dutyObjetivo
    ) {
      dutyActual =
        dutyObjetivo;
    }

    aplicarDutySinReiniciarTimer(
      dutyActual
    );
  }

  // Al terminar una rampa hasta cero, mantener ambos GPIO en LOW.
  if (
    dutyObjetivo <= 0.0 &&
    dutyActual <= 0.0
  ) {
    apagarPWM();
  }
}

// ============================================================
// RELEVADORES
// ============================================================

void setRelayFuente(
  bool encender
) {
  relayFuenteEncendido =
    encender;

  if (
    RELAY_FUENTE_ACTIVO_EN_LOW
  ) {
    digitalWrite(
      RELAY_FUENTE,
      encender ? LOW : HIGH
    );
  } else {
    digitalWrite(
      RELAY_FUENTE,
      encender ? HIGH : LOW
    );
  }
}

void setRelayCapacitores(
  bool encender
) {
  relayCapacitoresEncendido =
    encender;

  if (
    RELAY_CAP_ACTIVO_EN_LOW
  ) {
    digitalWrite(
      RELAY_CAPACITORES,
      encender ? LOW : HIGH
    );
  } else {
    digitalWrite(
      RELAY_CAPACITORES,
      encender ? HIGH : LOW
    );
  }
}

// ============================================================
// SENSOR HALL
// ============================================================

float convertirADCaVoltaje(
  float adc
) {
  return (
    adc *
    VREF /
    float(ADC_MAX)
  );
}

void calibrarCeroHall() {
  if (activo) {
    Serial.println(
      "ERROR: No calibrar cero con PWM activo"
    );

    return;
  }

  long suma = 0;
  const int muestras = 600;

  // Desechar lecturas iniciales.
  for (
    int i = 0;
    i < 20;
    i++
  ) {
    analogRead(HALL_PIN);
    delay(2);
  }

  for (
    int i = 0;
    i < muestras;
    i++
  ) {
    suma +=
      analogRead(HALL_PIN);

    delay(2);
  }

  ceroHallADC =
    suma / muestras;
}

float convertirADCaCorriente(
  float adc
) {
  float voltajeSensor =
    convertirADCaVoltaje(adc);

  float voltajeCero =
    convertirADCaVoltaje(
      ceroHallADC
    );

  float corriente =
    (
      voltajeSensor -
      voltajeCero
    ) /
    SENSIBILIDAD_V_A;

  corriente *=
    FACTOR_CALIBRACION;

  if (
    abs(corriente) <
    ZONA_MUERTA_A
  ) {
    corriente = 0.0;
  }

  return corriente;
}

float leerCorrienteInstantanea() {
  int adc =
    analogRead(HALL_PIN);

  return convertirADCaCorriente(
    adc
  );
}

// ============================================================
// PROTECCIÓN
// ============================================================

void proteccionRapidaCorriente() {
  if (!activo) {
    contadorSobrecorriente = 0;
    return;
  }

  unsigned long ahora =
    millis();

  if (
    ahora -
    ultimoChequeoProteccionMs <
    INTERVALO_PROTECCION_MS
  ) {
    return;
  }

  ultimoChequeoProteccionMs =
    ahora;

  float corriente =
    leerCorrienteInstantanea();

  if (
    abs(corriente) >
    LIMITE_CORRIENTE_A
  ) {
    contadorSobrecorriente++;
  } else {
    contadorSobrecorriente = 0;
  }

  if (
    contadorSobrecorriente <
    EVENTOS_SOBRECORRIENTE_REQUERIDOS
  ) {
    return;
  }

  Serial.println(
    "ALARM OVERCURRENT_RAPIDA"
  );

  Serial.print("I=");
  Serial.println(
    corriente,
    3
  );

  apagarPWM();

  setRelayFuente(false);
  setRelayCapacitores(false);

  Serial.println(
    "RELAY FUENTE OFF POR SEGURIDAD"
  );

  Serial.println(
    "RELAY CAP OFF POR SEGURIDAD"
  );

  contadorSobrecorriente = 0;
}

// ============================================================
// MEDICIÓN MANUAL
// ============================================================

void iniciarMedicion(
  String modo
) {
  sumaADC = 0;
  muestrasTomadas = 0;

  adcMinimo = ADC_MAX;
  adcMaximo = 0;

  ultimoMuestreoUs =
    micros();

  modoMedicion = modo;
  medicionEnCurso = true;

  Serial.println(
    "MEDICION_INICIADA"
  );
}

void procesarMedicionManual() {
  if (!medicionEnCurso) {
    return;
  }

  unsigned long ahora =
    micros();

  if (
    ahora -
    ultimoMuestreoUs <
    INTERVALO_MUESTREO_US
  ) {
    return;
  }

  ultimoMuestreoUs =
    ahora;

  int adc =
    analogRead(HALL_PIN);

  sumaADC += adc;
  muestrasTomadas++;

  if (adc < adcMinimo) {
    adcMinimo = adc;
  }

  if (adc > adcMaximo) {
    adcMaximo = adc;
  }

  if (
    muestrasTomadas >=
    MUESTRAS_MEDICION
  ) {
    medicionEnCurso = false;
    enviarResultadoMedicion();
  }
}

void enviarResultadoMedicion() {
  if (
    muestrasTomadas <= 0
  ) {
    Serial.println(
      "ERROR: Medicion sin muestras"
    );

    return;
  }

  float adcPromedio =
    sumaADC /
    float(muestrasTomadas);

  float voltajeSensor =
    convertirADCaVoltaje(
      adcPromedio
    );

  float corriente =
    convertirADCaCorriente(
      adcPromedio
    );

  float delta =
    corriente -
    corrienteAnterior;

  corrienteAnterior =
    corriente;

  String alarma = "NONE";

  if (
    abs(corriente) >
    LIMITE_CORRIENTE_A
  ) {
    alarma =
      "OVERCURRENT";
  }

  Serial.print("MEAS ");

  Serial.print("MODO=");
  Serial.print(modoMedicion);
  Serial.print(" ");

  Serial.print("I=");
  Serial.print(corriente, 3);
  Serial.print(" ");

  Serial.print("DELTA=");
  Serial.print(delta, 3);
  Serial.print(" ");

  Serial.print("V=");
  Serial.print(voltajeSensor, 3);
  Serial.print(" ");

  Serial.print("ADC=");
  Serial.print(adcPromedio, 1);
  Serial.print(" ");

  Serial.print("ADC0=");
  Serial.print(ceroHallADC);
  Serial.print(" ");

  Serial.print("ADCMIN=");
  Serial.print(adcMinimo);
  Serial.print(" ");

  Serial.print("ADCMAX=");
  Serial.print(adcMaximo);
  Serial.print(" ");

  Serial.print("PWM=");
  Serial.print(
    activo ? "ON" : "OFF"
  );
  Serial.print(" ");

  Serial.print("RELAY=");
  Serial.print(
    relayFuenteEncendido ?
    "ON" :
    "OFF"
  );
  Serial.print(" ");

  Serial.print("CAP=");
  Serial.print(
    relayCapacitoresEncendido ?
    "ON" :
    "OFF"
  );
  Serial.print(" ");

  Serial.print("DUTY=");
  Serial.print(dutyActual, 1);
  Serial.print(" ");

  Serial.print("DUTYOBJ=");
  Serial.print(dutyObjetivo, 1);
  Serial.print(" ");

  Serial.print("FREQ=");
  Serial.print(freqHz);
  Serial.print(" ");

  Serial.print("DEADUS=");
  Serial.print(deadtimeUs, 1);
  Serial.print(" ");

  Serial.print("ALARM=");
  Serial.println(alarma);

  if (
    alarma ==
    "OVERCURRENT"
  ) {
    Serial.println(
      "ALARM OVERCURRENT"
    );

    apagarPWM();

    setRelayFuente(false);
    setRelayCapacitores(false);

    Serial.println(
      "RELAY FUENTE OFF POR SEGURIDAD"
    );

    Serial.println(
      "RELAY CAP OFF POR SEGURIDAD"
    );
  }
}

// ============================================================
// SENSOR ULTRASÓNICO DE NIVEL AJ-SR04M
// ============================================================

void actualizarNivelUltrasonico() {
  const unsigned long ahora = millis();
  if (medicionNivelActiva) {
    bool listo;
    uint32_t duracion;
    noInterrupts();
    listo = ecoListo;
    duracion = duracionEcoUs;
    if (listo) ecoListo = false;
    interrupts();

    if (listo) {
      medicionNivelActiva = false;
      const float distanciaCm = (duracion * 0.0343f) / 2.0f;
      Serial.print("LEVEL DIST_CM=");
      Serial.print(distanciaCm, 1);
      Serial.println(" VALID=1");
    } else if (ahora - inicioEsperaEcoMs >= 30UL) {
      medicionNivelActiva = false;
      noInterrupts();
      ecoInicioDetectado = false;
      ecoListo = false;
      interrupts();
      Serial.println("LEVEL DIST_CM=0 VALID=0");
    }
    return;
  }

  if (ahora - ultimaLecturaNivelMs < 1000UL) return;
  ultimaLecturaNivelMs = ahora;

  noInterrupts();
  ecoInicioDetectado = false;
  ecoListo = false;
  interrupts();

  digitalWrite(LEVEL_TRIG_PIN, LOW);
  delayMicroseconds(3);
  digitalWrite(LEVEL_TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(LEVEL_TRIG_PIN, LOW);
  inicioEsperaEcoMs = millis();
  medicionNivelActiva = true;
}

// ============================================================
// COMANDOS SERIALES
// ============================================================

void leerSerial() {
  if (!Serial.available()) {
    return;
  }

  String cmd =
    Serial.readStringUntil('\n');

  cmd.trim();
  cmd.toUpperCase();

  if (
    cmd.length() == 0
  ) {
    return;
  }

  // ----------------------------------------------------------
  // FRECUENCIA
  // ----------------------------------------------------------

  if (
    cmd.startsWith("FREQ")
  ) {
    int nuevaFreq =
      cmd.substring(5).toInt();

    float dutyAnterior =
      dutyObjetivo;

    configurarPWMHardware(
      nuevaFreq,
      deadtimeUs,
      dutyActual
    );

    const float dutyMaximo =
      calcularDutyMaximoPermitido();

    if (dutyActual > dutyMaximo) {
      dutyActual = dutyMaximo;
    }

    dutyObjetivo =
      dutyAnterior > dutyMaximo ?
      dutyMaximo : dutyAnterior;

    return;
  }

  // ----------------------------------------------------------
  // DEADTIME
  // ----------------------------------------------------------

  if (
    cmd.startsWith("DEAD")
  ) {
    float nuevoDead =
      cmd.substring(5).toFloat();

    float dutyAnterior =
      dutyObjetivo;

    configurarPWMHardware(
      freqHz,
      nuevoDead,
      dutyActual
    );

    const float dutyMaximo =
      calcularDutyMaximoPermitido();

    if (dutyActual > dutyMaximo) {
      dutyActual = dutyMaximo;
    }

    dutyObjetivo =
      dutyAnterior > dutyMaximo ?
      dutyMaximo : dutyAnterior;

    return;
  }

  // ----------------------------------------------------------
  // START
  // ----------------------------------------------------------

  if (
    cmd.startsWith("START")
  ) {
    float nuevoDuty =
      cmd.substring(6).toFloat();

    iniciarPWM(
      nuevoDuty
    );

    return;
  }

  // ----------------------------------------------------------
  // DUTY
  // ----------------------------------------------------------

  if (
    cmd.startsWith("DUTY")
  ) {
    float nuevoDuty =
      cmd.substring(5).toFloat();

    if (nuevoDuty < 0.0) {
      nuevoDuty = 0.0;
    }

    const float dutyMaximo =
      calcularDutyMaximoPermitido();

    if (nuevoDuty > dutyMaximo) {
      nuevoDuty = dutyMaximo;
    }

    if (!activo) {
      iniciarPWM(
        nuevoDuty
      );
    } else {
      dutyObjetivo =
        nuevoDuty;

      Serial.print(
        "DUTY_OBJ SET "
      );

      Serial.print(
        dutyObjetivo,
        1
      );

      Serial.println("%");
    }

    return;
  }

  // ----------------------------------------------------------
  // STOP
  // ----------------------------------------------------------

  if (cmd == "STOP") {
    apagarPWM();
    return;
  }

  // ----------------------------------------------------------
  // DIAGNÓSTICO DE PINES
  // ----------------------------------------------------------

  if (cmd == "PINS") {
    Serial.print("PINS HIN=");
    Serial.print(
      digitalRead(HIN)
    );

    Serial.print(" LIN=");
    Serial.println(
      digitalRead(LIN)
    );

    return;
  }

  // ----------------------------------------------------------
  // RELEVADOR PRINCIPAL
  // ----------------------------------------------------------

  if (
    cmd == "RELAY ON"
  ) {
    setRelayFuente(true);

    Serial.println(
      "RELAY ON"
    );

    return;
  }

  if (
    cmd == "RELAY OFF"
  ) {
    setRelayFuente(false);

    Serial.println(
      "RELAY OFF"
    );

    return;
  }

  // ----------------------------------------------------------
  // RELEVADOR CAPACITORES
  // ----------------------------------------------------------

  if (
    cmd == "CAP ON" ||
    cmd == "CAP_RELAY ON" ||
    cmd == "CAPACITORES ON"
  ) {
    setRelayCapacitores(
      true
    );

    Serial.println(
      "CAP ON"
    );

    return;
  }

  if (
    cmd == "CAP OFF" ||
    cmd == "CAP_RELAY OFF" ||
    cmd == "CAPACITORES OFF"
  ) {
    setRelayCapacitores(
      false
    );

    Serial.println(
      "CAP OFF"
    );

    return;
  }

  // ----------------------------------------------------------
  // STATUS
  // ----------------------------------------------------------

  if (
    cmd == "STATUS"
  ) {
    imprimirStatus();
    return;
  }

  // ----------------------------------------------------------
  // MEDICIÓN
  // ----------------------------------------------------------

  if (
    cmd == "MEASURE"
  ) {
    iniciarMedicion(
      "MANUAL"
    );

    return;
  }

  // ----------------------------------------------------------
  // TARE / ZERO
  // ----------------------------------------------------------

  if (
    cmd == "TARE" ||
    cmd == "ZERO"
  ) {
    if (activo) {
      Serial.println(
        "ERROR: No se puede calibrar cero con PWM activo"
      );
    } else {
      calibrarCeroHall();

      Serial.print(
        "CERO_ADC "
      );

      Serial.println(
        ceroHallADC
      );

      Serial.print(
        "CERO_V "
      );

      Serial.println(
        convertirADCaVoltaje(
          ceroHallADC
        ),
        4
      );
    }

    return;
  }

  Serial.print(
    "Comando no reconocido: "
  );

  Serial.println(cmd);
}

// ============================================================
// STATUS
// ============================================================

void imprimirStatus() {
  Serial.print("STATUS ");

  Serial.print("PWM=");
  Serial.print(
    activo ? "ON" : "OFF"
  );

  Serial.print(" RELAY=");
  Serial.print(
    relayFuenteEncendido ?
    "ON" :
    "OFF"
  );

  Serial.print(" CAP=");
  Serial.print(
    relayCapacitoresEncendido ?
    "ON" :
    "OFF"
  );

  Serial.print(" DUTY_ACTUAL=");
  Serial.print(
    dutyActual,
    1
  );

  Serial.print(" DUTY_OBJETIVO=");
  Serial.print(
    dutyObjetivo,
    1
  );

  Serial.print(" FREQ=");
  Serial.print(freqHz);

  Serial.print(" DEADUS=");
  Serial.print(
    deadtimeUs,
    1
  );

  Serial.print(" CERO_ADC=");
  Serial.print(ceroHallADC);

  Serial.print(" CERO_V=");
  Serial.print(
    convertirADCaVoltaje(
      ceroHallADC
    ),
    4
  );

  Serial.print(" ADC_MAX=");
  Serial.print(ADC_MAX);

  Serial.print(" DUTY_MAX=");
  Serial.print(
    calcularDutyMaximoPermitido(),
    1
  );

  Serial.print(" FREQ_MIN=");
  Serial.print(FREQ_MIN_HZ);

  Serial.print(" FREQ_MAX=");
  Serial.print(FREQ_MAX_HZ);

  Serial.print(" PINS_HIN=");
  Serial.print(
    digitalRead(HIN)
  );

  Serial.print(" PINS_LIN=");
  Serial.println(
    digitalRead(LIN)
  );
}
