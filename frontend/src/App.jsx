import { Suspense, lazy } from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { LoadingSpinner } from './components/LoadingSpinner'
import { ProtectedRoute } from './components/ProtectedRoute'
import { AuthProvider } from './context/AuthContext'
import { ToastProvider } from './context/ToastContext'
import { MainLayout } from './layouts/MainLayout'
import { DashboardPage } from './pages/DashboardPage'
import { LoginPage } from './pages/LoginPage'
import { NotFoundPage } from './pages/NotFoundPage'
import { appQueryClient } from './utils/queryClient'

const AlertsPage = lazy(() => import('./pages/AlertsPage').then((m) => ({ default: m.AlertsPage })))
const CameraManagementPage = lazy(() =>
  import('./pages/CameraManagementPage').then((m) => ({ default: m.CameraManagementPage })),
)
const ChangePasswordPage = lazy(() =>
  import('./pages/ChangePasswordPage').then((m) => ({ default: m.ChangePasswordPage })),
)
const DetectionHistoryPage = lazy(() =>
  import('./pages/DetectionHistoryPage').then((m) => ({ default: m.DetectionHistoryPage })),
)
const FaceRegistrationPage = lazy(() =>
  import('./pages/FaceRegistrationPage').then((m) => ({ default: m.FaceRegistrationPage })),
)
const MobileCameraPage = lazy(() => import('./pages/MobileCamera').then((m) => ({ default: m.MobileCameraPage })))
const RegisteredFacesPage = lazy(() =>
  import('./pages/RegisteredFacesPage').then((m) => ({ default: m.RegisteredFacesPage })),
)
const ReportsPage = lazy(() => import('./pages/ReportsPage').then((m) => ({ default: m.ReportsPage })))
const SettingsPage = lazy(() => import('./pages/SettingsPage').then((m) => ({ default: m.SettingsPage })))
const TrackingPage = lazy(() => import('./pages/TrackingPage').then((m) => ({ default: m.TrackingPage })))
const VideoProcessingPage = lazy(() =>
  import('./pages/VideoProcessingPage').then((m) => ({ default: m.VideoProcessingPage })),
)

export function AppRoutes() {
  return (
    <Suspense fallback={<LoadingSpinner label="Loading page..." />}>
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
        <Route path="/monitoring" element={<Navigate to="/" replace />} />
        <Route path="/video-processing" element={<VideoProcessingPage />} />
        <Route path="/processing" element={<Navigate to="/video-processing" replace />} />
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
    </Suspense>
  )
}

export default function App() {
  return (
    <QueryClientProvider client={appQueryClient}>
      <BrowserRouter>
        <ToastProvider>
          <AuthProvider>
            <AppRoutes />
          </AuthProvider>
        </ToastProvider>
      </BrowserRouter>
    </QueryClientProvider>
  )
}
