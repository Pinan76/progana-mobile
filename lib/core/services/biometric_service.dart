import 'package:local_auth/local_auth.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

/// Acceso con biométricos (Face ID / huella) — OPT-IN por usuario.
///
/// El flag se guarda por `user.id` para que no se cruce entre cuentas en el
/// mismo dispositivo. Desbloquea la sesión de Supabase ya persistida: NO guarda
/// la contraseña del usuario en el teléfono.
class BiometricService {
  BiometricService._();
  static final BiometricService instance = BiometricService._();

  final LocalAuthentication _auth = LocalAuthentication();
  static const String _prefKey = 'biometric_enabled';

  String _key() {
    final uid = Supabase.instance.client.auth.currentUser?.id ?? 'anon';
    return '${_prefKey}_$uid';
  }

  /// ¿El dispositivo tiene biometría disponible y configurada?
  Future<bool> disponible() async {
    try {
      final soportado = await _auth.isDeviceSupported();
      final puede = await _auth.canCheckBiometrics;
      return soportado && puede;
    } catch (_) {
      return false;
    }
  }

  /// ¿El usuario actual activó el acceso biométrico?
  Future<bool> estaActivado() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      return prefs.getBool(_key()) ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<void> setActivado(bool valor) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(_key(), valor);
  }

  /// Muestra el prompt biométrico. Devuelve true si autenticó correctamente.
  /// Permite el PIN/patrón del dispositivo como respaldo (biometricOnly: false)
  /// para no dejar al usuario fuera si la biometría falla.
  Future<bool> autenticar(String motivo) async {
    try {
      return await _auth.authenticate(
        localizedReason: motivo,
        options: const AuthenticationOptions(
          biometricOnly: false,
          stickyAuth: true,
          useErrorDialogs: true,
        ),
      );
    } catch (_) {
      return false;
    }
  }
}
