import React from 'react';
import { createBrowserRouter, Navigate, useLocation } from 'react-router-dom';
import AppLayout from '../components/Layout';
import PlatformProtectedRoute from '../components/Platform/PlatformProtectedRoute';
import PlatformLayout from '../components/Platform/PlatformLayout';
import RoleProtectedRoute from '../components/RoleProtectedRoute';
import { useAuth } from '../contexts/AuthContext';
import { Spin } from 'antd';

const Login = React.lazy(() => import('../pages/Login/index'));
const Dashboard = React.lazy(() => import('../pages/Dashboard'));
const PositionsList = React.lazy(() => import('../pages/Positions/List'));
const PositionForm = React.lazy(() => import('../pages/Positions/Form'));
const QuestionBanksList = React.lazy(() => import('../pages/QuestionBanks/List'));
const QuestionBankUpload = React.lazy(() => import('../pages/QuestionBanks/Upload'));
const ResumesList = React.lazy(() => import('../pages/Resumes/List'));
const ResumeUpload = React.lazy(() => import('../pages/Resumes/Upload'));
const ResumeDetail = React.lazy(() => import('../pages/Resumes/Detail'));
const MyReviews = React.lazy(() => import('../pages/Reviews/MyReviews'));
const InterviewsList = React.lazy(() => import('../pages/Interviews/List'));
const InterviewScore = React.lazy(() => import('../pages/Interviews/Score'));
const InterviewResultPage = React.lazy(() => import('../pages/Interviews/Result'));
const PublicJobDetail = React.lazy(() => import('../pages/Public/JobDetail'));
const PublicCodingTest = React.lazy(() => import('../pages/Public/CodingTest'));
const CodingTestsList = React.lazy(() => import('../pages/CodingTests/List'));
const OffersList = React.lazy(() => import('../pages/Offers/List'));
const OfferTemplates = React.lazy(() => import('../pages/Offers/Templates'));
const UsersList = React.lazy(() => import('../pages/Settings/Users'));
const ProfileSettings = React.lazy(() => import('../pages/Settings/Profile'));
const SystemSettingsPage = React.lazy(() => import('../pages/Settings/System'));
const PublicReview = React.lazy(() => import('../pages/Public/Review'));
const WorkflowsList = React.lazy(() => import('../pages/Workflows/List'));
const WorkflowEditor = React.lazy(() => import('../pages/Workflows/Editor'));
const PlatformLogin = React.lazy(() => import('../pages/Platform/Login'));
const PlatformTenants = React.lazy(() => import('../pages/Platform/Tenants'));
const RecruitmentPerformance = React.lazy(() => import('../pages/RecruitmentPerformance'));
const RecruitmentQuality = React.lazy(() => import('../pages/RecruitmentQuality'));

const ProtectedRoute = ({ children }: { children: React.ReactNode }) => {
  const { isAuthenticated, loading } = useAuth();
  const location = useLocation();

  if (loading) {
    return <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh' }}><Spin size="large" /></div>;
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }
  return <>{children}</>;
};

const router = createBrowserRouter([
  {
    path: '/platform/login',
    element: <PlatformLogin />,
  },
  {
    path: '/platform',
    element: (
      <PlatformProtectedRoute>
        <PlatformLayout />
      </PlatformProtectedRoute>
    ),
    children: [
      { index: true, element: <Navigate replace to="/platform/tenants" /> },
      { path: 'tenants', element: <PlatformTenants /> },
    ],
  },
  {
    path: '/login',
    element: <Login />,
  },
  {
    path: '/public/jobs/:id',
    element: <PublicJobDetail />,
  },
  {
    path: '/public/:tenantCode/jobs/:id',
    element: <PublicJobDetail />,
  },
  {
    path: '/public/coding-tests/:token',
    element: <PublicCodingTest />,
  },
  {
    path: '/public/review/:token',
    element: (
      <ProtectedRoute>
        <PublicReview />
      </ProtectedRoute>
    ),
  },
  {
    path: '/',
    element: (
      <ProtectedRoute>
        <AppLayout />
      </ProtectedRoute>
    ),
    children: [
      {
        path: '/',
        element: <Navigate to="/dashboard" replace />,
      },
      {
        path: 'dashboard',
        element: <Dashboard />,
      },
      {
        path: 'recruitment-performance',
        element: (
          <RoleProtectedRoute roles={['admin', 'hr']}>
            <RecruitmentPerformance />
          </RoleProtectedRoute>
        ),
      },
      {
        path: 'positions',
        element: <PositionsList />,
      },
      {
        path: 'recruitment-quality',
        element: <RecruitmentQuality />,
      },
      {
        path: 'positions/new',
        element: <PositionForm />,
      },
      {
        path: 'positions/:id',
        element: <PositionForm />,
      },
      {
        path: 'question-banks',
        element: <QuestionBanksList />,
      },
      {
        path: 'question-banks/upload',
        element: <QuestionBankUpload />,
      },
      {
        path: 'resumes',
        element: (
          <RoleProtectedRoute roles={['admin', 'hr']} redirectTo="/resumes/my-reviews">
            <ResumesList />
          </RoleProtectedRoute>
        ),
      },
      {
        path: 'resumes/upload',
        element: (
          <RoleProtectedRoute roles={['admin', 'hr']} redirectTo="/resumes/my-reviews">
            <ResumeUpload />
          </RoleProtectedRoute>
        ),
      },
      {
        path: 'resumes/my-reviews',
        element: (
          <RoleProtectedRoute roles={['admin', 'interviewer']} redirectTo="/resumes">
            <MyReviews />
          </RoleProtectedRoute>
        ),
      },
      {
        path: 'resumes/:id',
        element: <ResumeDetail />,
      },
      {
        path: 'interviews',
        element: <InterviewsList />,
      },
      {
        path: 'interviews/:id/score',
        element: <InterviewScore />,
      },
      {
        path: 'interviews/:id/result',
        element: <InterviewResultPage />,
      },
      {
        path: 'coding-tests',
        element: <CodingTestsList />,
      },
      {
        path: 'offers',
        element: (
          <RoleProtectedRoute roles={['admin', 'hr']}>
            <OffersList />
          </RoleProtectedRoute>
        ),
      },
      {
        path: 'offers/templates',
        element: (
          <RoleProtectedRoute roles={['admin', 'hr']}>
            <OfferTemplates />
          </RoleProtectedRoute>
        ),
      },
      {
        path: 'settings/users',
        element: <UsersList />,
      },
      {
        path: 'settings/profile',
        element: <ProfileSettings />,
      },
      {
        path: 'settings/system',
        element: <SystemSettingsPage />,
      },
      {
        path: 'workflows',
        element: <WorkflowsList />,
      },
      {
        path: 'workflows/:id',
        element: <WorkflowEditor />,
      },
    ],
  },
]);

export default router;
