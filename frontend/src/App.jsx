import { BrowserRouter, Route, Routes } from 'react-router-dom'
import { ProtectedRoute } from './components/ProtectedRoute'
import { AuthProvider } from './context/AuthContext'
import { ToastProvider } from './context/ToastContext'
import { MainLayout } from './layouts/MainLayout'
import { AlertsPage } from './pages/AlertsPage'
import { CameraManagementPage } from './pages/CameraManagementPage'
import { ChangePasswordPage } from './pages/ChangePasswordPage'
import { DashboardPage } from './pages/DashboardPage'
import { DetectionHistoryPage } from './pages/DetectionHistoryPage'
import { FaceRegistrationPage } from './pages/FaceRegistrationPage'
import { FloorPlansPage } from './pages/FloorPlansPage'
import { LoginPage } from './pages/LoginPage'
import { MobileCameraPage } from './pages/MobileCamera'
import { MonitoringPage } from './pages/MonitoringPage'
import { NotFoundPage } from './pages/NotFoundPage'
import { ProcessingPage } from './pages/ProcessingPage'
import { RegisteredFacesPage } from './pages/RegisteredFacesPage'
import { ReportsPage } from './pages/ReportsPage'
import { SettingsPage } from './pages/SettingsPage'
import { TrackingPage } from './pages/TrackingPage'

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        path="/change-password"
        element={
          <ProtectedRoute allowedRoles={['admin', 'operator']} allowDuringPasswordChange>
            <ChangePasswordPage />
          </ProtectedRoute>
        }
      />

      <Route
        element={
          <ProtectedRoute allowedRoles={['admin', 'operator']}>
            <MainLayout />
          </ProtectedRoute>
        }
      >
        <Route path="/" element={<DashboardPage />} />
        <Route path="/monitoring" element={<MonitoringPage />} />
        <Route path="/processing" element={<ProcessingPage />} />
        <Route path="/mobile-camera" element={<MobileCameraPage />} />
        <Route path="/register" element={<FaceRegistrationPage />} />
        <Route path="/faces" element={<RegisteredFacesPage />} />
        <Route path="/history" element={<DetectionHistoryPage />} />
        <Route path="/tracking" element={<TrackingPage />} />
        <Route path="/alerts" element={<AlertsPage />} />
        <Route path="/reports" element={<ReportsPage />} />
        <Route
          path="/cameras"
          element={
            <ProtectedRoute allowedRoles={['admin']}>
              <CameraManagementPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/floor-plans"
          element={
            <ProtectedRoute allowedRoles={['admin']}>
              <FloorPlansPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/settings"
          element={
            <ProtectedRoute allowedRoles={['admin']}>
              <SettingsPage />
            </ProtectedRoute>
          }
        />
      </Route>

      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <ToastProvider>
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </ToastProvider>
    </BrowserRouter>
  )
}
